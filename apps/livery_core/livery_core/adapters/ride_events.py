"""Livery Ride doc_events → catalog events (Phase AM).

Thin wiring: a ride save that moved the dispatch status emits the
canonical event — trip.assigned when a driver lands, trip.status_changed
otherwise. Delivery is the Livery Event Outbox (at-least-once; CE
dedupes). Farm-in rides carry livery_booking_id so CE's projection can
join bench-originated lifecycle changes to the seam booking.
"""

from __future__ import annotations

from . import events
from .booking_events import _emit, frappe_site_slug

# statuses worth broadcasting; QUOTED is the birth state (booking.created
# already covers it), INVOICED is covered by invoice.paid
_BROADCAST = {"ASSIGNED", "EN_ROUTE", "AT_PICKUP", "IN_PROGRESS",
              "COMPLETED", "CANCELLED", "NO_SHOW"}


def on_update(doc, method=None):  # pragma: no cover — bench only
    status = getattr(doc, "status", "")
    if status not in _BROADCAST:
        return
    tenant = getattr(doc, "livery_tenant", "") or frappe_site_slug()
    booking_id = getattr(doc, "livery_booking_id", "") or ""
    if status == "ASSIGNED" and getattr(doc, "driver", None):
        event = events.trip_assigned(
            tenant=tenant, ride=doc.name,
            driver=doc.driver,
            vehicle=getattr(doc, "vehicle", "") or "")
    else:
        event = events.Event("trip.status_changed", tenant,
                             events._now(), {
                                 "ride": doc.name, "status": status})
    if booking_id:
        extra = {"booking_id": booking_id}
        if event.type == "trip.assigned":
            # CE's projector reads driver_id + vehicle_plate (ERPNext's
            # Vehicle is named by its plate).
            extra.update(driver_id=event.payload.get("driver", ""),
                         vehicle_plate=event.payload.get("vehicle", ""))
        object.__setattr__(event, "payload", {**event.payload, **extra})
    _emit(event)
