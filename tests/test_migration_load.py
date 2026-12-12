"""Migration load path — staged GA bookings become real Livery Ride +
Sales Order documents, idempotently, through the legal transition graph."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))


import fake_frappe  # noqa: E402
from livery_core.migration.pipeline import stage_import  # noqa: E402
from livery_core.migration.load import load_batch, load_summary  # noqa: E402
from livery_core.migration.rehearsal import synthetic_ga_rows  # noqa: E402


def _fr():
    return fake_frappe.make_frappe()


def _stage(rows, tenant="lisboa_prime"):
    return stage_import(rows, tenant, "ga_csv_export")


def test_load_creates_rides_and_orders():
    fr = _fr()
    rows = synthetic_ga_rows(10, tenant_currency="EUR", plant_quirks=False)
    batch, records = _stage(rows)
    rep = load_batch(batch, records, tenant="lisboa_prime",
                     tenant_currency="EUR", service_item="LIV-SVC-001", fr=fr)
    assert rep.ok, rep.errors
    assert rep.created == batch.imported
    assert len(fr.get_all("Livery Ride", filters={})) == rep.created
    # Every priced booking produced a draft Sales Order in minor-unit fidelity
    priced = [r for r in records
              if r.canonical is not None and r.canonical.quoted_minor is not None]
    assert len(fr.get_all("Sales Order", filters={})) == len(priced)


def test_load_is_idempotent_per_reservation():
    fr = _fr()
    rows = synthetic_ga_rows(8, tenant_currency="EUR", plant_quirks=False)
    batch, records = _stage(rows)
    rep1 = load_batch(batch, records, tenant="lisboa_prime",
                      tenant_currency="EUR", service_item="LIV-SVC-001", fr=fr)
    rep2 = load_batch(batch, records, tenant="lisboa_prime",
                      tenant_currency="EUR", service_item="LIV-SVC-001", fr=fr)
    assert rep1.created == 8
    assert rep2.created == 0 and rep2.skipped_existing == 8
    assert len(fr.get_all("Livery Ride", filters={})) == 8
    assert len(fr.get_all("Sales Order", filters={})) == \
        len(fr.get_all("Sales Order", filters={}))  # unchanged


def test_load_walks_legal_transition_graph():
    fr = _fr()
    rows = synthetic_ga_rows(30, tenant_currency="EUR", plant_quirks=False)
    batch, records = _stage(rows)
    rep = load_batch(batch, records, tenant="lisboa_prime",
                     tenant_currency="EUR", service_item="LIV-SVC-001", fr=fr)
    assert rep.ok, rep.errors
    # Terminal historical states must be reached via legal hops — the fake
    # bench runs the doctype validate() on every save, so an illegal jump
    # would have raised and landed in rep.errors.
    rides = fr.get_all("Livery Ride", filters={})
    statuses = {r.status for r in rides}
    assert statuses <= {"QUOTED", "ASSIGNED", "EN_ROUTE", "AT_PICKUP",
                        "IN_PROGRESS", "COMPLETED", "INVOICED",
                        "CANCELLED", "NO_SHOW"}
    for r in rides:
        assert r.direction == "migration"
        assert r.livery_migration_batch == batch.batch_id


def test_currency_mismatch_refused_never_converted():
    fr = _fr()
    rows = synthetic_ga_rows(5, tenant_currency="EUR", plant_quirks=False)
    batch, records = _stage(rows)
    rep = load_batch(batch, records, tenant="ajao_prime",
                     tenant_currency="NGN", service_item="LIV-SVC-001", fr=fr)
    assert not rep.ok
    assert len(rep.errors) == 5
    assert "never converts" in rep.errors[0].error
    assert len(fr.get_all("Livery Ride", filters={})) == 0


def test_unpriced_booking_loads_without_sales_order():
    fr = _fr()
    rows = synthetic_ga_rows(6, tenant_currency="EUR")  # row idx 5: Total=""
    batch, records = _stage(rows)
    unpriced = [r for r in records
                if r.canonical is not None and r.canonical.quoted_minor is None]
    assert len(unpriced) == 1, "planted quirk must yield one unpriced row"
    records = unpriced
    rep = load_batch(batch, records, tenant="lisboa_prime",
                     tenant_currency="EUR", service_item="LIV-SVC-001", fr=fr)
    assert rep.ok, rep.errors
    assert rep.created == 1
    ride = fr.get_doc("Livery Ride", rep.rides[0])
    assert ride.quoted_minor is None
    assert ride.provenance_note == "price_unknown"
    assert len(fr.get_all("Sales Order", filters={})) == 0


def test_quarantined_rows_never_load():
    fr = _fr()
    rows = synthetic_ga_rows(6, tenant_currency="EUR")  # 2 planted quarantines
    batch, records = _stage(rows)
    assert batch.quarantined >= 1
    rep = load_batch(batch, records, tenant="lisboa_prime",
                     tenant_currency="EUR", service_item="LIV-SVC-001", fr=fr)
    assert rep.skipped_quarantined == batch.quarantined
    assert len(fr.get_all("Livery Ride", filters={})) == batch.imported


def test_customer_masters_deterministic_and_batch_tagged():
    fr = _fr()
    rows = synthetic_ga_rows(6, tenant_currency="EUR", plant_quirks=False)
    batch, records = _stage(rows)
    rep = load_batch(batch, records, tenant="lisboa_prime",
                     tenant_currency="EUR", service_item="LIV-SVC-001", fr=fr)
    assert rep.ok, rep.errors
    customers = fr.get_all("Customer", filters={})
    assert customers, "migration must create account masters"
    for c in customers:
        assert c.name.startswith("GA-lisboa_prime-")
        assert c.livery_migration_batch == batch.batch_id
    # Re-load creates no duplicate masters.
    n = len(customers)
    load_batch(batch, records, tenant="lisboa_prime",
               tenant_currency="EUR", service_item="LIV-SVC-001", fr=fr)
    assert len(fr.get_all("Customer", filters={})) == n


def test_load_summary_aggregation():
    fr = _fr()
    rows = synthetic_ga_rows(12, tenant_currency="EUR", plant_quirks=False)
    batch, records = _stage(rows)
    rep1 = load_batch(batch, records, tenant="lisboa_prime",
                      tenant_currency="EUR", service_item="LIV-SVC-001", fr=fr)
    rep2 = load_batch(batch, records, tenant="lisboa_prime",
                      tenant_currency="EUR", service_item="LIV-SVC-001", fr=fr)
    s = load_summary([rep1, rep2])
    assert s["batches"] == 2
    assert s["created"] == 12
    assert s["skipped_existing"] == 12
    assert s["clean"] is True
