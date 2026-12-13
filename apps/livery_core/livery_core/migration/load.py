"""Migration load path (report Ch. 8 §8.3) — staged CanonicalBookings become
real ERPNext documents.

The pipeline (`pipeline.py`) stages GA rows; this module LOADS them:

- One Livery Ride (+ draft Sales Order) per staged booking, keyed by the GA
  reservation number (`livery_booking_id`) — re-running a batch is a no-op,
  never a duplicate ride. The cutover delta-sync relies on exactly this.
- Customer masters are found-or-created by deterministic migration name
  (`GA-{tenant}-{account}`), tagged with the batch id, so parallel-run
  account statements reconcile against the same customers GA used.
- Historical rides are walked to their GA status through the LEGAL
  transition graph hop by hop — never a direct write — so every migrated
  ride carries the same audit trail as a natively-dispatched one. A status
  the graph cannot reach (e.g. NO_SHOW path rules) lands in the report as
  an error, never a forced state.
- Money discipline: quoted_minor is integer minor units end to end; a row
  without a price loads with quoted_minor=None and
  provenance_note="price_unknown" — it is NEVER estimated. Currency must
  match the tenant currency; a mismatch refuses the row (never converted).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from ..dispatch.doctype.livery_ride.livery_ride import transition_path
from .pipeline import ImportBatch, StagingRecord


@dataclass
class LoadError:
    external_id: str
    error: str


@dataclass
class LoadReport:
    batch_id: str
    tenant: str
    created: int = 0
    skipped_existing: int = 0
    skipped_quarantined: int = 0
    errors: list[LoadError] = field(default_factory=list)
    rides: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _import_frappe(fr):
    if fr is None:
        from ..bench_compat import bench
        return bench()
    return fr


def _find_ride(fr, external_id: str) -> Optional[str]:
    rows = fr.get_all("Livery Ride",
                      filters={"livery_booking_id": external_id},
                      pluck="name")
    return rows[0] if rows else None


def _find_or_create_customer(fr, *, tenant: str, account: str,
                             batch_id: str) -> str:
    """Deterministic migration customer master. The account name comes from
    the GA export verbatim; the migration tag keeps these masters
    distinguishable from organically-created ones in the parallel run."""
    name = f"GA-{tenant}-{account}"
    rows = fr.get_all("Customer", filters={"name": name}, pluck="name")
    if rows:
        return rows[0]
    cust = fr.get_doc({
        "doctype": "Customer",
        "name": name,
        "customer_name": account,
        "customer_group": "Migration",
        "livery_migration_batch": batch_id,
    })
    cust.insert(ignore_permissions=True)
    return name


def load_batch(batch: ImportBatch, records: list[StagingRecord], *,
               tenant: str, tenant_currency: str,
               service_item: str, fr=None) -> LoadReport:
    """Load one staged import batch into Livery Ride + Sales Order docs.

    `records` are the staging rows returned by `stage_import` alongside the
    batch summary. `service_item` must exist as an Item master — like
    farm-in sync, the loader refuses to invent the revenue item (no phantom
    ledger lines).
    """
    fr = _import_frappe(fr)
    report = LoadReport(batch_id=batch.batch_id, tenant=tenant)
    for rec in records:
        if rec.status != "imported" or rec.canonical is None:
            report.skipped_quarantined += 1
            continue
        b = rec.canonical
        try:
            ride_name = _load_one(fr, batch=batch, rec=rec, tenant=tenant,
                                  tenant_currency=tenant_currency,
                                  service_item=service_item, report=report)
            if ride_name is not None:
                report.rides.append(ride_name)
        except Exception as e:  # per-row quarantine, batch continues
            report.errors.append(LoadError(external_id=b.external_id,
                                           error=str(e)))
    return report


def _load_one(fr, *, batch: ImportBatch, rec: StagingRecord, tenant: str,
              tenant_currency: str, service_item: str,
              report: LoadReport) -> Optional[str]:
    b = rec.canonical
    existing = _find_ride(fr, b.external_id)
    if existing is not None:
        report.skipped_existing += 1
        return None

    if b.currency != tenant_currency:
        raise ValueError(
            f"currency {b.currency} != tenant currency {tenant_currency} — "
            "migration never converts; fix the export or the tenant")

    customer = _find_or_create_customer(fr, tenant=tenant,
                                        account=b.customer,
                                        batch_id=batch.batch_id)

    so = None
    if b.quoted_minor is not None:
        so = fr.get_doc({
            "doctype": "Sales Order",
            "customer": customer,
            "currency": b.currency,
            "livery_booking_id": b.external_id,
            "items": [{"item_code": service_item, "qty": 1,
                       "rate": b.quoted_minor / 100}],
        })
        so.insert(ignore_permissions=True)

    target_status = b.status
    # Born QUOTED; walk the legal graph to the GA-mapped status.
    path = transition_path("QUOTED", target_status)
    if path is None:
        raise ValueError(
            f"GA status {target_status} unreachable from QUOTED for "
            f"{b.external_id} — refusing to force an illegal state")

    ride = fr.get_doc({
        "doctype": "Livery Ride",
        "sales_order": so.name if so is not None else None,
        "status": "QUOTED",
        "service_class": b.service_class,
        "pickup_at": b.pickup_at,
        "pickup_address": b.pickup_address,
        "dropoff_address": b.dropoff_address,
        "passenger": b.passenger,
        "currency": b.currency,
        "quoted_minor": b.quoted_minor,
        "direction": "migration",
        "livery_booking_id": b.external_id,
        "livery_tenant": tenant,
        "livery_migration_batch": batch.batch_id,
        "provenance": b.provenance,
        "provenance_note": "" if b.quoted_minor is not None else "price_unknown",
    })
    ride.insert(ignore_permissions=True)
    for step in path:
        ride.status = step
        ride.save(ignore_permissions=True)  # each hop is legally validated

    report.created += 1
    return ride.name


def load_summary(reports: list[LoadReport]) -> dict:
    """Cutover-report numbers across parallel-run batches."""
    return {
        "batches": len(reports),
        "created": sum(r.created for r in reports),
        "skipped_existing": sum(r.skipped_existing for r in reports),
        "skipped_quarantined": sum(r.skipped_quarantined for r in reports),
        "errors": sum(len(r.errors) for r in reports),
        "clean": all(r.ok for r in reports),
    }
