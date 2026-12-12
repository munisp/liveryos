"""Bench surface for the passenger app (Phase AT).

    GET  /api/method/livery_core.api.passenger_api.history
    GET  /api/method/livery_core.api.passenger_api.receipt
    POST /api/method/livery_core.api.passenger_api.rate_ride

All reads come from Livery Ride rows owned by the passenger's contact —
no cross-passenger leakage by construction (filter first, render second).
"""

from __future__ import annotations

import json

DOCTYPE = "Livery Ride"


def _import_frappe(fr):
    if fr is not None:
        return fr
    from ..bench_compat import bench  # noqa: PLC0415 — bench only
    return bench()


def _whitelist(fn, methods=("POST",)):
    try:
        import frappe  # noqa: PLC0415
        return frappe.whitelist(methods=list(methods))(fn)
    except ImportError:
        return fn


def history(passenger_contact: str, *, fr=None) -> list:
    """Ride history for one passenger, newest-ish first (store order).
    Amounts per ride in the ride's own currency — never blended."""
    fr = _import_frappe(fr)
    docs = fr.get_all(DOCTYPE, filters={"passenger_contact": passenger_contact})
    return [{
        "ride_id": d.name,
        "status": d.status,
        "pickup_address": d.pickup_address,
        "dropoff_address": d.dropoff_address,
        "pickup_at": str(d.pickup_at),
        # Frappe stores an unset Int as 0, so 0 means "no final fare yet"
        "amount_minor": d.final_minor or d.quoted_minor,
        "amount_label": ("final" if d.final_minor
                         else "quoted"),  # honest: quoted ≠ final
        "currency": d.currency,
        "rating": getattr(d, "livery_rating", None),
    } for d in docs]


def receipt(ride_id: str, passenger_contact: str, *, fr=None) -> dict:
    """Itemized receipt markdown: base fare + extras lines + tip, each in
    the ride's currency. Refuses cross-passenger reads."""
    fr = _import_frappe(fr)
    doc = fr.get_doc(DOCTYPE, ride_id)
    if doc is None or doc.passenger_contact != passenger_contact:
        raise ValueError("unknown ride")  # no existence leak either
    extras = json.loads(getattr(doc, "livery_extras", None) or "[]")
    base = doc.final_minor or doc.quoted_minor  # unset Int is 0 on Frappe
    ccy = doc.currency
    lines = [
        f"# Receipt — ride {ride_id}",
        "",
        f"- {doc.pickup_address} → {doc.dropoff_address}",
        f"- Pickup: {doc.pickup_at}",
        f"- Status: {doc.status}",
        "",
        "| Item | Amount |",
        "|---|---:|",
        f"| Base fare | {base / 100:,.2f} {ccy} |",
    ]
    extras_total = 0
    for e in extras:
        amt = e.get("amount_minor", 0)
        extras_total += amt
        lines.append(f"| {e.get('kind')} | {amt / 100:,.2f} {ccy} |")
    tip = getattr(doc, "livery_tip_minor", None) or 0
    if tip:
        lines.append(f"| Tip | {tip / 100:,.2f} {ccy} |")
    lines += ["",
              f"**Total: {(base + extras_total + tip) / 100:,.2f} {ccy}**",
              "",
              "_Amounts are in the ride's original currency; no conversion "
              "applied._"]
    return {"ride_id": ride_id, "total_minor": base + extras_total + tip,
            "currency": ccy, "markdown": "\n".join(lines)}


@_whitelist
def rate_ride(ride_id: str, passenger_contact: str, rating: int,
              tip_minor: int = 0, *, fr=None) -> dict:
    """Passenger rates a COMPLETED ride (1-5) with an optional tip.
    Re-rating is allowed and overwrites (latest opinion wins, labeled);
    rating someone else's ride or an unfinished ride is refused."""
    fr = _import_frappe(fr)
    doc = fr.get_doc(DOCTYPE, ride_id)
    if doc is None or doc.passenger_contact != passenger_contact:
        raise ValueError("unknown ride")
    if doc.status != "COMPLETED":
        raise ValueError(f"ride is {doc.status} — only a completed ride "
                         "can be rated")
    if not (1 <= int(rating) <= 5):
        raise ValueError("rating must be 1-5")
    if int(tip_minor) < 0:
        raise ValueError("tip must be non-negative")
    doc.livery_rating = int(rating)
    doc.livery_tip_minor = int(tip_minor)
    doc.save(ignore_permissions=True)
    fr.logger("livery.rating").info(
        {"rating": "recorded", "ride": ride_id, "stars": int(rating)})
    return {"ride_id": ride_id, "rating": int(rating),
            "tip_minor": int(tip_minor)}
