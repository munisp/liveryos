"""Bench surface for instant payouts (driver-initiated).

REST:
    POST /api/method/livery_core.api.instant_payout_api.request
    GET  /api/method/livery_core.api.instant_payout_api.status

Thin wrapper over funds/instant_payouts.py.  Persistence on the
Livery Instant Payout DocType.  Every function takes fr=None so the
SAME code paths run under fake_frappe in CI.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Optional

from ..funds.instant_payouts import (
    FeeConfig,
    InstantPayout,
    InstantPayoutError,
    LimitConfig,
    batch_adjustment_for_instant,
    compensate_failed,
    FINISHED_RIDE_STATES,
    compute_eligible,
    process_instant_payout,
    request_instant_payout,
)
from ..funds.payouts import EarningLine

DOCTYPE = "Livery Instant Payout"
RIDE_DOCTYPE = "Livery Ride"
BATCH_DOCTYPE = "Livery Payout Batch"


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


def _to_earning_lines(lines_json: str) -> list[EarningLine]:
    out = []
    for l in json.loads(lines_json):
        out.append(EarningLine(
            ride_id=l["ride_id"], driver_id=l["driver_id"],
            amount_minor=int(l["amount_minor"]), currency=l["currency"],
            earned_at=datetime.fromisoformat(l["earned_at"]),
            kind=l.get("kind", "earning")))
    return out


def _from_doc(doc) -> InstantPayout:
    return InstantPayout(
        payout_id=doc.name,
        tenant=doc.tenant,
        driver_id=doc.driver_id,
        currency=doc.currency,
        gross_minor=int(doc.gross_minor),
        fee_minor=int(doc.fee_minor),
        net_minor=int(doc.net_minor),
        status=doc.status,
        idempotency_key=doc.idempotency_key or "",
        settlement_key=doc.settlement_key or "",
        requested_at=datetime.fromisoformat(doc.requested_at)
        if doc.requested_at else datetime.now(timezone.utc),
        processed_at=datetime.fromisoformat(doc.processed_at)
        if getattr(doc, "processed_at", None) else None,
        provenance=json.loads(doc.provenance) if doc.provenance else {},
    )


def _to_doc_data(payout: InstantPayout) -> dict:
    return {
        "doctype": DOCTYPE,
        "name": payout.payout_id,
        "payout_id": payout.payout_id,
        "tenant": payout.tenant,
        "driver_id": payout.driver_id,
        "currency": payout.currency,
        "gross_minor": payout.gross_minor,
        "fee_minor": payout.fee_minor,
        "net_minor": payout.net_minor,
        "status": payout.status,
        "idempotency_key": payout.idempotency_key,
        "settlement_key": payout.settlement_key,
        "requested_at": payout.requested_at.isoformat(),
        "processed_at": payout.processed_at.isoformat() if payout.processed_at else None,
        "provenance": json.dumps(payout.provenance),
    }


def _eligible_rides(fr, driver_id: str, currency: str) -> list[dict]:
    """Finished rides (COMPLETED or INVOICED) for the driver, in the shape
    compute_eligible expects. Livery Ride links the chauffeur in `driver`
    (a Driver record); the domain calls it driver_id."""
    names = fr.get_all(RIDE_DOCTYPE, filters={
        "driver": driver_id,
        "currency": currency,
        "status": ["in", sorted(FINISHED_RIDE_STATES)],
    }, pluck="name")
    out = []
    for name in names:
        doc = fr.get_doc(RIDE_DOCTYPE, name)
        if doc is None:
            continue
        out.append({
            "driver_id": doc.driver,
            "currency": doc.currency,
            "status": doc.status,
            "settlement_status": getattr(doc, "settlement_status", "") or "",
            "driver_earning_minor": int(getattr(doc, "driver_earning_minor", 0) or 0),
        })
    return out


def _batched_lines(fr, driver_id: str, currency: str) -> list[EarningLine]:
    """Fetch earning lines from existing PAID or APPROVED batches."""
    docs = fr.get_all(BATCH_DOCTYPE, filters={
        "driver_id": driver_id,
        "currency": currency,
    })
    out = []
    for d in docs:
        if d.status not in ("PAID", "APPROVED"):
            continue
        lines = json.loads(d.lines) if isinstance(d.lines, str) else d.lines
        for l in lines:
            out.append(EarningLine(
                ride_id=l["ride_id"], driver_id=driver_id,
                amount_minor=int(l["amount_minor"]), currency=currency,
                earned_at=datetime.fromisoformat(l["earned_at"]),
                kind=l.get("kind", "earning")))
    return out


def _prior_instant_payouts(fr, driver_id: str, currency: str) -> list[InstantPayout]:
    docs = fr.get_all(DOCTYPE, filters={
        "driver_id": driver_id,
        "currency": currency,
    })
    return [_from_doc(d) for d in docs]


def request(
    tenant: str,
    driver_id: str,
    currency: str,
    gross_minor: int,
    *,
    fee_flat_minor: int = 0,
    fee_pct_bps: int = 0,
    per_day_cap_minor: int = 50000,
    per_amount_cap_minor: int = 20000,
    min_balance_minor: int = 500,
    fr=None,
) -> dict:
    """Request an instant payout.  Validates eligibility, fees, limits,
    and persists the request.  Idempotent: duplicate requests in the
    same window return the existing row."""
    fr = _import_frappe(fr)
    fee_config = FeeConfig(currency=currency, flat_minor=fee_flat_minor,
                          pct_bps=fee_pct_bps)
    limit_config = LimitConfig(
        currency=currency,
        per_day_cap_minor=per_day_cap_minor,
        per_amount_cap_minor=per_amount_cap_minor,
        min_balance_minor=min_balance_minor)

    rides = _eligible_rides(fr, driver_id, currency)
    batched = _batched_lines(fr, driver_id, currency)
    prior = _prior_instant_payouts(fr, driver_id, currency)

    try:
        payout = request_instant_payout(
            tenant=tenant,
            driver_id=driver_id,
            currency=currency,
            requested_gross_minor=int(gross_minor),
            fee_config=fee_config,
            limit_config=limit_config,
            rides=rides,
            already_batched_lines=batched,
            prior_instant_payouts=prior,
        )
    except InstantPayoutError as e:
        fr.logger("livery.instant_payouts").error(
            {"instant_payout": "rejected", "driver": driver_id,
             "currency": currency, "reason": str(e)})
        return {"ok": False, "reason": str(e)}

    # Idempotency: check for existing payout with same idempotency key
    existing = fr.get_doc(DOCTYPE, payout.payout_id)
    if existing is not None:
        fr.logger("livery.instant_payouts").info(
            {"instant_payout": "duplicate", "payout_id": payout.payout_id})
        return {"ok": True, "payout_id": payout.payout_id,
                "status": existing.status, "created": False}
    # Also check by idempotency key (same daily window)
    docs = fr.get_all(DOCTYPE, filters={
        "idempotency_key": payout.idempotency_key,
        "driver_id": driver_id,
        "currency": currency,
    })
    if docs:
        existing = docs[0]
        fr.logger("livery.instant_payouts").info(
            {"instant_payout": "duplicate-idem", "payout_id": existing.name})
        return {"ok": True, "payout_id": existing.name,
                "status": existing.status, "created": False}

    fr.get_doc(_to_doc_data(payout)).insert(ignore_permissions=True)
    fr.logger("livery.instant_payouts").info(
        {"instant_payout": "requested", "payout_id": payout.payout_id,
         "gross": payout.gross_minor, "net": payout.net_minor})
    return {"ok": True, "payout_id": payout.payout_id,
            "status": payout.status, "created": True}


def status(payout_id: str, *, fr=None) -> dict:
    """Get the status of an instant payout."""
    fr = _import_frappe(fr)
    doc = fr.get_doc(DOCTYPE, payout_id)
    if doc is None:
        return {"ok": False, "reason": "unknown payout"}
    payout = _from_doc(doc)
    return {
        "ok": True,
        "payout_id": payout.payout_id,
        "status": payout.status,
        "driver_id": payout.driver_id,
        "currency": payout.currency,
        "gross_minor": payout.gross_minor,
        "fee_minor": payout.fee_minor,
        "net_minor": payout.net_minor,
        "provenance": payout.provenance,
    }


def process(
    payout_id: str,
    *,
    psp_payout_fn=None,
    fraud_check_fn=None,
    fr=None,
) -> dict:
    """Process an instant payout through PSP + fraud gate.
    Transitions REQUESTED -> PROCESSING -> PAID/FAILED/REJECTED."""
    fr = _import_frappe(fr)
    doc = fr.get_doc(DOCTYPE, payout_id)
    if doc is None:
        raise InstantPayoutError(f"unknown payout {payout_id}")
    payout = _from_doc(doc)

    if payout.status != "REQUESTED":
        return {"ok": False, "reason": f"cannot process from {payout.status}"}

    if psp_payout_fn is None:
        raise InstantPayoutError("psp_payout_fn required")

    processed = process_instant_payout(
        payout, psp_payout_fn=psp_payout_fn, fraud_check_fn=fraud_check_fn)

    doc.status = processed.status
    doc.processed_at = processed.processed_at.isoformat() if processed.processed_at else None
    doc.provenance = json.dumps(processed.provenance)
    doc.save(ignore_permissions=True)

    if processed.status == "FAILED":
        compensate_failed(processed)
        fr.logger("livery.instant_payouts").error(
            {"instant_payout": "failed", "payout_id": payout_id,
             "provenance": processed.provenance})
    else:
        fr.logger("livery.instant_payouts").info(
            {"instant_payout": "processed", "payout_id": payout_id,
             "status": processed.status})

    return {"ok": True, "payout_id": payout_id, "status": processed.status}


def my_eligible(driver_id: str, currency: str, *, fr=None) -> dict:
    """Driver-facing: show eligible amount before requesting."""
    fr = _import_frappe(fr)
    rides = _eligible_rides(fr, driver_id, currency)
    batched = _batched_lines(fr, driver_id, currency)
    prior = _prior_instant_payouts(fr, driver_id, currency)
    eligible = compute_eligible(
        driver_id, currency,
        rides=rides,
        already_batched_lines=batched,
        prior_instant_payouts=prior)
    return {"driver_id": driver_id, "currency": currency,
            "eligible_minor": eligible}


# Instant-payout limits per currency, in minor units. The old fixed defaults (per request 20000, per day
# 50000) meant EUR 200 but only NGN 200 a request. Site config `livery_instant_payout_limits` overrides
# them per currency, e.g. {"NGN": {"per_amount_cap_minor": 10000000}}.
DEFAULT_PAYOUT_LIMITS = {
    "NGN": {"per_amount_cap_minor": 10_000_000, "per_day_cap_minor": 25_000_000, "min_balance_minor": 50_000},
    "EUR": {"per_amount_cap_minor": 50_000, "per_day_cap_minor": 100_000, "min_balance_minor": 500},
}
_LIMIT_KEYS = ("per_amount_cap_minor", "per_day_cap_minor", "min_balance_minor",
               "fee_flat_minor", "fee_pct_bps")


def payout_limits(currency: str, site_config: "dict | None" = None) -> dict:
    """The limits that apply to a payout in currency: built-in defaults, then the site's own."""
    cur = (currency or "").upper()
    out = dict(DEFAULT_PAYOUT_LIMITS.get(cur, {}))
    own = ((site_config or {}).get("livery_instant_payout_limits") or {}).get(cur) or {}
    for k in _LIMIT_KEYS:
        v = own.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            out[k] = v
    return out


@_whitelist
def request_endpoint(tenant: str, driver_id: str, currency: str,
                     gross_minor: int) -> dict:
    import frappe  # noqa: PLC0415 bench only
    out = request(tenant, driver_id, currency, gross_minor,
                  **payout_limits(currency, dict(frappe.conf)))
    # Instant means instant: pay on the market's rail right away when one is configured.
    if out.get("ok") and out.get("status") == "REQUESTED":
        out["payout"] = process_with_rails(out["payout_id"])
    return out


def driver_destination(driver_id: str, *, fr=None):
    """The driver's payout method and account, from the Driver record's livery_payout_* fields."""
    from ..adapters.payments.hub_payouts import PayoutDestination  # noqa: PLC0415
    fr = _import_frappe(fr)
    return PayoutDestination.from_driver(fr.get_doc("Driver", driver_id))


def process_with_rails(payout_id: str, *, rails=None, fr=None) -> dict:
    """Process one REQUESTED payout on the driver's rail (SEPA Instant / MB WAY in Portugal, NIBSS NIP in
    Nigeria). Without a configured rails service the payout stays REQUESTED: nothing is pretended."""
    from ..adapters.payments.hub_payouts import HubPayouts  # noqa: PLC0415
    fr = _import_frappe(fr)
    rails = rails if rails is not None else HubPayouts.from_env()
    if rails is None:
        return {"ok": False, "payout_id": payout_id, "status": "REQUESTED",
                "reason": "No payout rails service is configured; the payout waits."}
    detail = {}

    def psp_payout_fn(driver_id, net_minor, currency):
        detail.update(rails.pay(payout_id=payout_id, dest=driver_destination(driver_id, fr=fr),
                                amount_minor=net_minor, currency=currency))
        return detail

    out = process(payout_id, psp_payout_fn=psp_payout_fn, fr=fr)
    if detail:
        out["rail"] = {k: v for k, v in detail.items() if k != "paid"}
    return out


def process_requested(*, rails=None, fr=None) -> list:
    """Scheduler: process payouts left REQUESTED (rails were down or not yet configured when requested)."""
    fr = _import_frappe(fr)
    done = []
    for row in fr.get_all(DOCTYPE, filters={"status": "REQUESTED"}):
        done.append(process_with_rails(row.name, rails=rails, fr=fr))
    return done


@_whitelist
def status_endpoint(payout_id: str) -> dict:
    return status(payout_id)
