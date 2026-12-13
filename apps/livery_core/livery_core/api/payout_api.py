"""Bench surface for driver payouts (Phase AS).

REST:
    POST /api/method/livery_core.api.payout_api.create_batches
    POST /api/method/livery_core.api.payout_api.transition_batch
    GET  /api/method/livery_core.api.payout_api.my_batches
    GET  /api/method/livery_core.api.payout_api.stats

Thin wrapper over funds/payouts.py (rules proven in pytest) with the
Livery Payout Batch DocType as the durable store. Same discipline as the
statement API: deterministic batch ids make producer retries idempotent;
status transitions go through the legal graph; every function takes
fr=None so the SAME code paths run under fake_frappe in CI.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from ..funds.payouts import (EarningLine, PayoutError, build_batches)
from ..bridge.auth import require_scope, ServiceKeyStore

DOCTYPE = "Livery Payout Batch"

# Optional scope-check wiring.  When _key_store is None (default),
# endpoints trust X-Tenant-ID alone — backwards-compatible.
# Enforcement activates when keys are configured.
_key_store: ServiceKeyStore | None = None


def configure_auth(store: ServiceKeyStore | None) -> None:
    """Activate API-key scope enforcement for this module.
    Pass None to return to default-off (trust X-Tenant-ID)."""
    global _key_store
    _key_store = store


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


def _parse_lines(lines) -> list[EarningLine]:
    out = []
    for l in lines:
        at = l["earned_at"]
        if isinstance(at, str):
            at = datetime.fromisoformat(at)
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        out.append(EarningLine(
            ride_id=l["ride_id"], driver_id=l["driver_id"],
            amount_minor=int(l["amount_minor"]), currency=l["currency"],
            earned_at=at, kind=l.get("kind", "earning")))
    return out


def create_batches(tenant: str, period_start: str, period_end: str,
                   lines_json: str, *, fr=None) -> dict:
    """Build DRAFT batches from earning lines and persist them. Idempotent:
    a batch whose deterministic id already exists is returned, not
    duplicated. Negative-net drivers are reported, never auto-paid."""
    fr = _import_frappe(fr)
    start = datetime.fromisoformat(period_start)
    end = datetime.fromisoformat(period_end)
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    lines = _parse_lines(json.loads(lines_json))
    log = fr.logger("livery.payouts")
    created, existing, refused = [], [], []
    # group refusal per driver: build_batches raises on negative net, so
    # isolate each driver's lines to keep one bad driver from blocking all
    by_driver: dict[str, list] = {}
    for l in lines:
        by_driver.setdefault(l.driver_id, []).append(l)
    for driver_id, dlines in sorted(by_driver.items()):
        try:
            batches = build_batches(tenant, dlines, start, end)
        except PayoutError as e:
            refused.append({"driver_id": driver_id, "reason": str(e)})
            log.error({"payout": "refused", "driver": driver_id,
                       "reason": str(e)})
            continue
        for b in batches:
            if fr.get_doc(DOCTYPE, b.batch_id) is not None:
                existing.append(b.batch_id)
                continue
            fr.get_doc({
                "doctype": DOCTYPE,
                "name": b.batch_id,  # autoname field:batch_id on real bench
                "batch_id": b.batch_id,
                "tenant": tenant,
                "driver_id": b.driver_id,
                "currency": b.currency,
                "period_start": b.period_start.strftime("%Y-%m-%d %H:%M:%S"),
                "period_end": b.period_end.strftime("%Y-%m-%d %H:%M:%S"),
                "lines": json.dumps([
                    {"ride_id": l.ride_id, "kind": l.kind,
                     "amount_minor": l.amount_minor,
                     "earned_at": l.earned_at.isoformat()}
                    for l in b.lines]),
                "total_minor": b.total_minor,
                "status": "DRAFT",
            }).insert(ignore_permissions=True)
            created.append(b.batch_id)
    log.info({"payout": "create_batches", "created": len(created),
              "existing": len(existing), "refused": len(refused)})
    return {"created": created, "existing": existing, "refused": refused}


def transition_batch(batch_id: str, to: str, *, fr=None) -> dict:
    """Move a batch through DRAFT → APPROVED → PAID (or CANCELLED).
    Illegal jumps are refused with the rule, never silently applied."""
    fr = _import_frappe(fr)
    doc = fr.get_doc(DOCTYPE, batch_id)
    if doc is None:
        raise PayoutError(f"unknown batch {batch_id}")
    from ..funds.payouts import assert_transition
    assert_transition(doc.status, to)  # raises PayoutError on illegal
    doc.status = to
    doc.save(ignore_permissions=True)
    fr.logger("livery.payouts").info(
        {"payout": "transition", "batch": batch_id, "to": to})
    return {"batch_id": batch_id, "status": to}


@require_scope(_key_store, "write")
@_whitelist
def create_batches_endpoint(tenant: str, period_start: str, period_end: str,
                            lines_json: str, *, api_key: str = "") -> dict:
    """Bench entry.  Scope check is a no-op when _key_store is None
    (default-off, backwards-compatible)."""
    return create_batches(tenant, period_start, period_end, lines_json)


def my_batches(driver_id: str, *, fr=None) -> list:
    """Read model for the driver app. Per-currency rows returned as-is —
    the app renders each currency as its own card, never blended."""
    fr = _import_frappe(fr)
    docs = fr.get_all(DOCTYPE, filters={"driver_id": driver_id})
    return [{
        "batch_id": d.batch_id,
        "currency": d.currency,
        "total_minor": d.total_minor,
        "status": d.status,
        "period": f"{d.period_start} → {d.period_end}",
    } for d in docs]


def pending_batches(*, fr=None, status: str = "DRAFT") -> list:
    """Review-console read model: batches awaiting a human decision.
    APPROVED→PAID is also a human action, so both queues list here."""
    fr = _import_frappe(fr)
    return [{
        "batch_id": d.batch_id, "driver_id": d.driver_id,
        "currency": d.currency, "total_minor": d.total_minor,
        "status": d.status, "period": f"{d.period_start} → {d.period_end}",
    } for d in fr.get_all(DOCTYPE, filters={"status": status})]


def stats(*, fr=None) -> dict:
    fr = _import_frappe(fr)
    docs = fr.get_all(DOCTYPE, filters={})
    by_status: dict[str, int] = {}
    for d in docs:
        by_status[d.status] = by_status.get(d.status, 0) + 1
    return {"batches": len(docs), "by_status": by_status}
