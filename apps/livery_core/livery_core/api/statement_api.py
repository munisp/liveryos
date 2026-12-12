"""Bench surface for affiliate settlement statements (Phase AQ-1).

REST:
    POST /api/method/livery_core.api.statement_api.record_settlement
    POST /api/method/livery_core.api.statement_api.generate_statement

Scheduler (hooks.py, weekly):
    livery_core.api.statement_api.weekly_statements

Thin wrapper: persistence on the Livery Farm Settlement DocType (append-
only, idempotent by settlement_key), all aggregation/render rules live in
affiliates/statements.py (proven in pytest). Every function takes fr=None
so the SAME code paths run under fake_frappe in CI.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from ..affiliates.engine import FarmSettlement
from ..affiliates.statements import build_statement, render_markdown
from ..adapters import frappe_outbox
from ..adapters.events import Event
from ..bridge.auth import require_scope, ServiceKeyStore

DOCTYPE = "Livery Farm Settlement"

# Optional scope-check wiring.  Default-off; enforcement activates
# when keys are configured via configure_auth().
_key_store: ServiceKeyStore | None = None


def configure_auth(store: ServiceKeyStore | None) -> None:
    global _key_store
    _key_store = store


def _import_frappe(fr):
    if fr is not None:
        return fr
    from ..bench_compat import bench  # noqa: PLC0415 — bench only
    return bench()


def _whitelist_post(fn):
    """Decorator: @frappe.whitelist(methods=['POST']) on bench, plain in pytest."""
    try:
        import frappe  # noqa: PLC0415
        return frappe.whitelist(methods=["POST"])(fn)
    except ImportError:
        return fn


def settlement_key(booking_ref: str, direction: str, partner_ref: str) -> str:
    return f"{booking_ref}:{direction}:{partner_ref}"


def record_settlement(booking_ref: str, tenant: str, partner_ref: str,
                      direction: str, gross_minor: int,
                      partner_minor: Optional[int] = None,
                      operator_minor: Optional[int] = None,
                      currency: str = "EUR",
                      split_pct: Optional[str] = None,
                      settled_at: Optional[str] = None, *, fr=None) -> dict:
    """Persist one settlement. Idempotent: a retry with the same
    (booking_ref, direction, partner_ref) returns the existing row —
    never a duplicate, never an error storm for producer retries."""
    fr = _import_frappe(fr)
    key = settlement_key(booking_ref, direction, partner_ref)
    if fr.get_doc(DOCTYPE, key) is not None:
        fr.logger("livery.statements").info(
            {"settlement": "duplicate-ignored", "key": key})
        return {"settlement_key": key, "created": False}
    when = settled_at or datetime.now(timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S")
    doc = fr.get_doc({
        "doctype": DOCTYPE,
        "name": key,  # autoname field:settlement_key on a real bench
        "settlement_key": key,
        "booking_ref": booking_ref,
        "tenant": tenant,
        "partner_ref": partner_ref,
        "direction": direction,
        "gross_minor": int(gross_minor),
        "partner_minor": None if partner_minor is None else int(partner_minor),
        "operator_minor": None if operator_minor is None
        else int(operator_minor),
        "currency": currency,
        "split_pct": split_pct,
        "settled_at": when,
    })
    doc.insert(ignore_permissions=True)
    fr.logger("livery.statements").info({"settlement": "recorded", "key": key})
    return {"settlement_key": key, "created": True}


def _doc_to_settlement(doc) -> FarmSettlement:
    at = doc.settled_at
    if isinstance(at, str):
        at = datetime.fromisoformat(at).replace(
            tzinfo=timezone.utc) if at else datetime.now(timezone.utc)
    elif at is not None and at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)  # Frappe returns naive datetimes
    return FarmSettlement(
        booking_ref=doc.booking_ref,
        tenant=doc.tenant,
        partner_ref=doc.partner_ref,
        direction=doc.direction,
        gross_minor=doc.gross_minor,
        partner_minor=doc.partner_minor,
        operator_minor=doc.operator_minor,
        currency=doc.currency,
        split_pct=Decimal(doc.split_pct) if doc.split_pct else None,
        settled_at=at,
    )


@require_scope(_key_store, "read")
@_whitelist_post
def generate_statement(partner_ref: str, tenant: str,
                       period_start: str, period_end: str, *, fr=None,
                       api_key: str = "") -> dict:
    """Aggregate the partner's settlements in [period_start, period_end]
    into a deterministic statement. Regeneration is idempotent — same
    window + same rows = same statement_id."""
    fr = _import_frappe(fr)
    start = datetime.fromisoformat(period_start)
    end = datetime.fromisoformat(period_end)
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    docs = fr.get_all(DOCTYPE,
                      filters={"partner_ref": partner_ref, "tenant": tenant})
    settles = [_doc_to_settlement(d) for d in docs]
    settles = [s for s in settles if start <= s.settled_at <= end]
    stmt = build_statement(tenant, partner_ref, start, end, settles)
    return {
        "statement_id": stmt.statement_id,
        "partner_ref": partner_ref,
        "line_count": stmt.line_count,
        "unpriced_lines": list(stmt.unpriced_lines),
        "nets": {b.currency: b.net_minor for b in stmt.buckets},
        "markdown": render_markdown(stmt),
    }


def weekly_statements(*, fr=None, today: Optional[datetime] = None) -> dict:
    """Scheduler entry: last-7-day statement for every partner with
    activity, emitted onto the outbox as affiliate.statement_ready so CE
    (and ops mail) subscribe through the normal event path — no side-door
    email code here."""
    fr = _import_frappe(fr)
    now = today or datetime.now(timezone.utc)
    end = now
    start = now - timedelta(days=7)
    docs = fr.get_all(DOCTYPE, filters={})
    partners = sorted({(d.tenant, d.partner_ref) for d in docs})
    emitted = []
    for tenant, partner_ref in partners:
        stmt = generate_statement(partner_ref, tenant,
                                  start.isoformat(), end.isoformat(), fr=fr)
        ev = Event(type="affiliate.statement_ready", tenant=tenant,
                   occurred_at=now,
                   payload={
                       "partner_ref": partner_ref,
                       "statement_id": stmt["statement_id"],
                       "line_count": stmt["line_count"],
                       "nets": stmt["nets"],
                       "markdown": stmt["markdown"],
                   })
        frappe_outbox.emit(ev, fr=fr)
        emitted.append(stmt["statement_id"])
        fr.logger("livery.statements").info(
            {"statement": "weekly", "partner": partner_ref,
             "id": stmt["statement_id"]})
    return {"emitted": emitted, "partners": len(partners)}


def stats(*, fr=None) -> dict:
    """Honest operator surface: settlement row counts. Never 503s — an
    empty DocType is a valid state, unlike a missing durable store."""
    fr = _import_frappe(fr)
    docs = fr.get_all(DOCTYPE, filters={})
    return {"settlements": len(docs),
            "partners": len({d.partner_ref for d in docs})}
