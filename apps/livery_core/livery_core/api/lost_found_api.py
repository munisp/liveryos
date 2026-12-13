"""Bench surface for lost & found (Phase AS).

REST:
    POST /api/method/livery_core.api.lost_found_api.report_case
    GET  /api/method/livery_core.api.lost_found_api.ride_cases
    POST /api/method/livery_core.api.lost_found_api.suggest

Rules live in dispatch/lost_found.py (proven in pytest). A case is born
LOST or FOUND; match suggestions are SUGGESTIONS — a human confirms
(matched_case is never set by the matcher itself).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from uuid import uuid4

from ..dispatch.lost_found import LostFoundCase, suggest_matches

DOCTYPE = "Livery Lost Found"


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


def _site_tz(fr) -> str:
    try:
        return fr.utils.get_system_timezone() or "UTC"
    except Exception:  # noqa: BLE001 — test doubles without utils
        return "UTC"


def _doc_to_case(d, tz: str = "UTC") -> LostFoundCase:
    """reported_at is stored in site time (what the desk shows); `tz`
    names that zone so the case — and its CE event — carry true UTC."""
    at = d.reported_at
    if isinstance(at, str):
        at = datetime.fromisoformat(at)
    if isinstance(at, datetime) and at.tzinfo is None:
        from zoneinfo import ZoneInfo  # noqa: PLC0415
        at = at.replace(tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)
    return LostFoundCase(
        case_id=d.case_id, tenant=d.tenant, ride=d.ride,
        reporter=d.reporter, status=d.status, description=d.description,
        reported_at=at, contact=d.contact or "",
        matched_case=d.matched_case or None)


def _site_time(fr, at: datetime) -> str:
    """UTC instant -> the site-time string Datetime fields hold."""
    from zoneinfo import ZoneInfo  # noqa: PLC0415
    return at.astimezone(ZoneInfo(_site_tz(fr))).strftime("%Y-%m-%d %H:%M:%S")


@_whitelist
def report_case(tenant: str, ride: str, reporter: str, status: str,
                description: str, contact: str = "", *, fr=None) -> dict:
    """File a LOST or FOUND case. Idempotent per content: the same
    reporter filing the identical description twice for one ride returns
    the existing case (double-taps are not two cases)."""
    fr = _import_frappe(fr)
    case = LostFoundCase(
        case_id=uuid4().hex[:16], tenant=tenant, ride=ride,
        reporter=reporter, status=status, description=description,
        reported_at=datetime.now(timezone.utc), contact=contact)
    existing = fr.get_all(DOCTYPE, filters={
        "tenant": tenant, "ride": ride, "reporter": reporter,
        "status": status, "description": description})
    if existing:
        return {"case_id": existing[0].case_id, "created": False}
    fr.get_doc({
        "doctype": DOCTYPE,
        "name": case.case_id,
        "case_id": case.case_id,
        "tenant": tenant, "ride": ride, "reporter": reporter,
        "status": status, "description": description,
        "reported_at": _site_time(fr, case.reported_at),
        "contact": contact, "matched_case": "",
    }).insert(ignore_permissions=True)
    fr.logger("livery.lostfound").info(
        {"lostfound": "reported", "case": case.case_id, "status": status})
    _notify_ce_incident(fr, case)
    return {"case_id": case.case_id, "created": True}


def _notify_ce_incident(fr, case: LostFoundCase) -> None:
    """Phase BF reverse seam: every incident case also crosses to CE as an
    `incident.reported` outbox event so the demand side opens a triaged
    case (CE dedupes on the deterministic event id). Honest degrade: if
    the outbox is not wired the case still exists locally and the failure
    is logged — the seam never blocks operations on the ground."""
    try:
        from ..adapters import frappe_outbox
        from ..adapters.events import incident_reported
        booking_id = ""
        try:
            rows = fr.get_all("Livery Ride", filters={"name": case.ride},
                              pluck="livery_booking_id", limit=1)
            booking_id = rows[0] if rows else ""
        except Exception:
            booking_id = ""
        event = incident_reported(
            case.tenant, case_id=case.case_id, ride=case.ride,
            reporter=case.reporter, status=case.status,
            description=case.description, booking_id=booking_id,
            occurred_at=case.reported_at)
        # The doc's after_insert already sent it when the case came in
        # through report_case: the id is deterministic, so skip a repeat.
        if fr.get_all(frappe_outbox.OUTBOX_DOCTYPE,
                      filters={"name": event.event_id}, limit=1):
            return
        frappe_outbox.emit(event, fr=fr)
    except Exception as e:  # noqa: BLE001 — degrade, never block the case
        fr.logger("livery.lostfound").error(
            {"outbox_emit_failed": str(e), "event_type": "incident.reported"})


def ride_cases(ride: str, *, fr=None) -> list:
    fr = _import_frappe(fr)
    return [{"case_id": d.case_id, "status": d.status,
             "reporter": d.reporter, "description": d.description,
             "matched_case": d.matched_case or None}
            for d in fr.get_all(DOCTYPE, filters={"ride": ride})]


def confirm_match(case_id: str, other_case_id: str, *, fr=None) -> dict:
    """A HUMAN operator confirms a suggested match. Both cases must exist,
    be one LOST and one FOUND, and belong to the same tenant. Sets
    matched_case on both and moves both to MATCHED via the legal
    transition graph (LOST/FOUND → SEARCHING → MATCHED)."""
    from ..dispatch.lost_found import assert_transition
    fr = _import_frappe(fr)
    a = fr.get_doc(DOCTYPE, case_id)
    b = fr.get_doc(DOCTYPE, other_case_id)
    if a is None or b is None:
        raise ValueError("both cases must exist")
    if a.tenant != b.tenant:
        raise ValueError("cross-tenant matches are never allowed")
    if {a.status, b.status} - {"LOST", "FOUND", "SEARCHING", "HELD"}:
        raise ValueError(f"cannot match {a.status} with {b.status}")
    if a.status == b.status:
        raise ValueError("a match is LOST x FOUND, never same-kind")
    # legal walks only: LOST → SEARCHING → MATCHED; FOUND → HELD → MATCHED
    NEXT = {"LOST": "SEARCHING", "FOUND": "HELD"}
    for doc, other in ((a, b), (b, a)):
        if doc.status in NEXT:
            assert_transition(doc.status, NEXT[doc.status])
            doc.status = NEXT[doc.status]
            doc.save(ignore_permissions=True)
        assert_transition(doc.status, "MATCHED")
        doc.status = "MATCHED"
        doc.matched_case = other.case_id
        doc.save(ignore_permissions=True)
    fr.logger("livery.lostfound").info(
        {"lostfound": "matched", "a": case_id, "b": other_case_id})
    return {"matched": [case_id, other_case_id]}


def suggest(case_id: str, threshold: float = 0.5, *, fr=None) -> list:
    """Match suggestions for one case against the tenant's open cases.
    LOST x FOUND only; the human operator confirms — nothing here sets
    matched_case."""
    fr = _import_frappe(fr)
    doc = fr.get_doc(DOCTYPE, case_id)
    if doc is None:
        return []
    case = _doc_to_case(doc)
    pool = [_doc_to_case(d) for d in fr.get_all(
        DOCTYPE, filters={"tenant": case.tenant})]
    hits = suggest_matches(case, pool, threshold=threshold)
    return [{"case_id": h.case_id, "ride": h.ride,
             "description": h.description} for h in hits]
