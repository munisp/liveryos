"""Supply-fleet application intake (Phase BF reverse seam).

A prospective affiliate fleet applies on the LiveryOS side (the supply
side owns the relationship with vehicles and drivers); the application
crosses to concierge-engine as a `partnerlead.submitted` outbox event and
lands in CE's partner vetting queue (kind=partner, PENDING). CE's lead
service dedupes on phone/email and on the deterministic event id, so a
double-submit is absorbed, never duplicated.

REST:
    POST /api/method/livery_core.api.partner_lead_api.submit

PII fence: only what the applicant self-declared crosses the seam —
fleet name, one contact, market, size, notes. No driver rosters, no
trip history.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid5, NAMESPACE_URL

from ..adapters import frappe_outbox
from ..adapters.events import partnerlead_submitted
from ..bridge.concierge_bridge import MARKET_CURRENCY


class PartnerLeadError(ValueError):
    pass


def _import_frappe(fr):
    if fr is not None:
        return fr
    from ..bench_compat import bench  # noqa: PLC0415 — bench only
    return bench()


def _whitelist(fn):
    try:
        import frappe  # noqa: PLC0415
        return frappe.whitelist(methods=["POST"])(fn)
    except ImportError:
        return fn


def application_id_for(tenant: str, fleet_name: str, contact: str) -> str:
    """Deterministic application id: the same fleet re-applying with the
    same contact gets the same id — CE's dedupe chain (event id -> lead
    phone/email) then absorbs the repeat instead of stacking rows."""
    return "pfa_" + uuid5(
        NAMESPACE_URL,
        f"liveryos:partner-application:{tenant}:{fleet_name.strip().lower()}"
        f":{contact.strip().lower()}").hex[:24]


@_whitelist
def submit(tenant: str, fleet_name: str, contact_name: str,
           phone: str = "", email: str = "", market: str = "",
           fleet_size: int = 0, notes: str = "", *, fr=None) -> dict:
    """Validate + emit. Nothing is stored locally: CE is the system of
    record for partner vetting; LiveryOS only vouches the application
    crossed the seam (event_id is the receipt)."""
    fr = _import_frappe(fr)
    fleet_name = (fleet_name or "").strip()
    contact_name = (contact_name or "").strip()
    phone = (phone or "").strip()
    email = (email or "").strip()
    market = (market or "").strip().upper()
    if not fleet_name or not contact_name:
        raise PartnerLeadError("fleet_name and contact_name are required")
    if not phone and not email:
        raise PartnerLeadError(
            "a phone or email is required — a lead CE cannot contact is "
            "not a lead")
    if market not in MARKET_CURRENCY:
        raise PartnerLeadError(
            f"market must be one of {sorted(MARKET_CURRENCY)} — currency "
            "fence: a fleet operates in exactly one market")
    app_id = application_id_for(tenant, fleet_name, phone or email)
    ev = partnerlead_submitted(
        tenant, application_id=app_id, fleet_name=fleet_name,
        contact_name=contact_name, phone=phone, email=email,
        market=market, fleet_size=int(fleet_size or 0), notes=notes or "",
        occurred_at=datetime.now(timezone.utc))
    frappe_outbox.emit(ev, fr=fr)
    fr.logger("livery.partnerlead").info(
        {"partnerlead": "submitted", "application_id": app_id,
         "event_id": ev.event_id, "market": market})
    return {"application_id": app_id, "event_id": ev.event_id,
            "submitted": True}
