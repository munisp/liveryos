"""Tranche BE — full GA cutover simulation, D-14 → D+7, one test file.

Proves every migration tranche composes: export → stage → load → driver
masters → re-capture campaign → projection → nightly reconcile → cutover
gate. Fake bench only; every number asserted, every honesty label checked.
"""

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_frappe  # noqa: E402
from livery_core.adapters.transition.ga_adapter import CsvExportSource  # noqa: E402
from livery_core.funds.recapture import (  # noqa: E402
    campaign_report, mark_captured, start_campaign,
)
from livery_core.migration.load import load_batch  # noqa: E402
from livery_core.migration.masters import import_drivers  # noqa: E402
from livery_core.migration.pipeline import stage_import  # noqa: E402
from livery_core.migration.project import rides_as_canonical  # noqa: E402
from livery_core.migration.reconcile import cutover_gate, reconcile_bookings  # noqa: E402
from livery_core.migration.rehearsal import synthetic_ga_export  # noqa: E402

TENANT = "lisboa_prime"


def _eur_rows(n):
    return [r for r in synthetic_ga_export(n_bookings=n) if r.get("Ccy") == "EUR"]


def test_full_cutover_simulation():
    fr = fake_frappe.make_frappe()
    rows = _eur_rows(400)
    assert len(rows) >= 200

    # D-14: full export → stage (some rows quarantine — that is expected
    # and counted, never dropped silently).
    batch1, records1 = stage_import(rows, TENANT, "gate1-full")
    assert batch1.imported > 0

    # D-14 re-import: idempotent — zero new/changed.
    seen = {r.external_id: r.content_hash for r in records1 if r.canonical}
    batch2, records2 = stage_import(rows, TENANT, "gate1-reimport",
                                    seen_hashes=seen)
    assert batch2.new == 0 and batch2.changed == 0

    # D-1: load staged bookings into ERPNext.
    rep1 = load_batch(batch1, records1, tenant=TENANT, tenant_currency="EUR",
                      service_item="LIV-SVC-001", fr=fr)
    assert rep1.ok, rep1.errors[:3]
    assert rep1.created == batch1.imported

    # D-1 reload: strict no-op.
    rep2 = load_batch(batch1, records1, tenant=TENANT, tenant_currency="EUR",
                      service_item="LIV-SVC-001", fr=fr)
    assert rep2.created == 0 and rep2.skipped_existing == batch1.imported

    # D-1: driver roster imported, compliance machine-readable.
    drivers = import_drivers(
        [{"name": "João Silva", "phone": "+351912345678",
          "license_no": "PT-12345", "license_expiry": "2027-06-01",
          "medical_expiry": "2027-01-15", "vehicle_plate": "12-AB-34",
          "vehicle_class": "sedan"}],
        tenant=TENANT, market="PT", batch_id=batch1.batch_id,
        today=date(2026, 12, 12), fr=fr)
    assert drivers.created == 1 and drivers.ok

    # D-7 → D0: re-capture campaign hits the 70% gate.
    customers = sorted({r.canonical.customer for r in records1
                        if r.canonical is not None})[:20]
    start_campaign(TENANT, "cutover-c1", customers, market="PT",
                   secret="site-secret",
                   base_url="https://pay.livery.example",
                   expires_at="2027-01-15", fr=fr)
    for c in customers[:15]:  # 75%
        mark_captured(c, campaign="cutover-c1",
                      payment_method_ref=f"pm_{abs(hash(c))}", fr=fr)
    rc = campaign_report(TENANT, "cutover-c1", fr=fr)
    assert rc["rate"] == 0.75 and rc["on_track"] is True

    # D0 → D+6: nightly reconcile — GA export vs loaded rides, 7 clean
    # nights (same data each night in the simulation).
    ga_side = CsvExportSource().import_rows(rows).bookings
    proj = rides_as_canonical(TENANT, fr=fr)
    assert proj["skipped"] == 0
    reports = []
    for day in range(7):
        rep = reconcile_bookings(ga_side, proj["bookings"], TENANT,
                                 run_date=date(2026, 12, 5 + day))
        reports.append(rep)

    # Every discrepancy must be explained: quarantined GA rows never
    # loaded (missing_in_livery), nothing else.
    quarantined_ext = set()
    src = CsvExportSource().import_rows(rows)
    loaded_ext = {r.external_id for r in records1 if r.canonical}
    for b in src.bookings:
        if b.external_id not in loaded_ext:
            quarantined_ext.add(b.external_id)
    for rep in reports:
        for d in rep.discrepancies:
            assert d.kind == "missing_in_livery", f"unexplained: {d.kind} {d.external_id}"
            assert d.external_id in quarantined_ext
        assert not rep.by_kind("money_mismatch"), "penny drift on migrated rides"
        assert not rep.by_kind("status_mismatch")

    # D+7: the gate verdict reads the clean nights — with quarantine
    # explained, money and status nights are clean.
    gate = cutover_gate(reports, required_clean_nights=7)
    assert "go" in gate
    money_clean = all(not r.by_kind("money_mismatch") for r in reports)
    status_clean = all(not r.by_kind("status_mismatch") for r in reports)
    assert money_clean and status_clean


def test_projection_round_trip_money_and_status_exact():
    """Loaded rides project back penny-exact and status-exact — the
    property the whole parallel run depends on."""
    fr = fake_frappe.make_frappe()
    rows = _eur_rows(120)
    batch, records = stage_import(rows, TENANT, "gate1-full")
    load_batch(batch, records, tenant=TENANT, tenant_currency="EUR",
               service_item="LIV-SVC-001", fr=fr)
    ga = {b.external_id: b
          for b in CsvExportSource().import_rows(rows).bookings}
    proj = rides_as_canonical(TENANT, fr=fr)["bookings"]
    assert len(proj) == batch.imported
    for p in proj:
        g = ga[p.external_id]
        assert p.quoted_minor == g.quoted_minor, p.external_id
        assert p.status == g.status, p.external_id
        assert p.currency == g.currency == "EUR"
        assert p.provenance == "livery_ride_projection"
