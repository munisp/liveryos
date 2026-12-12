"""Projection: loaded Livery Ride docs → CanonicalBooking, so the nightly
parallel-run reconciliation (`reconcile_bookings`) compares GA's export
against what the loader actually landed — the same shape on both sides,
the same penny-exact money rules.

Only migration-direction rides are projected (farm-in and native rides are
reconciled through their own paths); rides without a booking id are
skipped with a count, never silently dropped from the denominator.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from ..adapters.transition.ga_adapter import CanonicalBooking


def _import_frappe(fr):
    if fr is None:
        from ..bench_compat import bench
        return bench()
    return fr


def _parse_pickup(raw: object) -> datetime:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if raw:
        s = str(raw).strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    # No usable pickup time: reconcile on identity/money/status only.
    return datetime(1970, 1, 1, tzinfo=timezone.utc)


def rides_as_canonical(tenant: str, *, fr=None,
                       batch_id: Optional[str] = None) -> dict:
    """Project this tenant's migrated rides to CanonicalBookings.

    Returns {"bookings": [...], "skipped": n} — skipped counts rides that
    carry no livery_booking_id (a loader bug; surfaced, never hidden)."""
    fr = _import_frappe(fr)
    filters = {"direction": "migration", "livery_tenant": tenant}
    if batch_id:
        filters["livery_migration_batch"] = batch_id
    rows = fr.get_all("Livery Ride", filters=filters)
    bookings, skipped = [], 0
    for r in rows:
        ext_id = getattr(r, "livery_booking_id", None)
        if not ext_id:
            skipped += 1
            continue
        bookings.append(CanonicalBooking(
            external_id=ext_id,
            customer=getattr(r, "livery_tenant", "") or "",
            passenger=getattr(r, "passenger", "") or "",
            pickup_at=_parse_pickup(getattr(r, "pickup_at", None)),
            pickup_address=getattr(r, "pickup_address", "") or "",
            dropoff_address=getattr(r, "dropoff_address", "") or "",
            service_class=getattr(r, "service_class", "") or "",
            status=r.status,
            quoted_minor=getattr(r, "quoted_minor", None),
            currency=r.currency,
            provenance="livery_ride_projection",
        ))
    return {"bookings": bookings, "skipped": skipped}
