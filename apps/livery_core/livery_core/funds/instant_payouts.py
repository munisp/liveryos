"""Driver-initiated instant payouts of accrued-but-unpaid earnings.

An instant payout lets a driver request immediate payment of their
accrued earnings, bypassing the weekly batch cycle.  Money rules:

- Eligibility: completed+settled rides only, per-currency, minus
  amounts already paid out (via weekly batch or previous instant).
- Fee: configurable flat or percentage, in minor units, per currency.
- Limits: per-day cap, per-amount cap, minimum balance required.
- Idempotent: settlement_key-style key (driver:currency:window hash).
- State machine: REQUESTED -> PROCESSING -> PAID | FAILED | REJECTED.
- Compensation: on FAILED, the held amount is returned to accrual.
- Reconciliation: instant payouts appear as negative adjustments in
  the next weekly batch so batch totals stay penny-exact.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

from .payouts import EarningLine, PayoutError


INSTANT_PAYOUT_VERSION = "instant_payout/1.0"

# A ride is the driver's finished work once COMPLETED; it stays so after the
# client is invoiced (INVOICED). Counting only COMPLETED made the earning
# vanish the moment the ride was billed.
FINISHED_RIDE_STATES = frozenset({"COMPLETED", "INVOICED"})

LEGAL_INSTANT_TRANSITIONS = {
    "REQUESTED": {"PROCESSING", "REJECTED"},
    "PROCESSING": {"PAID", "FAILED", "REJECTED"},
    "PAID": set(),
    "FAILED": set(),
    "REJECTED": set(),
}


class InstantPayoutError(RuntimeError):
    pass


def assert_instant_transition(frm: str, to: str) -> None:
    if frm == to:
        return
    if to not in LEGAL_INSTANT_TRANSITIONS.get(frm, set()):
        raise InstantPayoutError(f"illegal instant payout transition {frm} -> {to}")


@dataclass(frozen=True)
class FeeConfig:
    """Fee model for instant payouts — flat, percentage, or both."""
    currency: str
    flat_minor: int = 0          # e.g. 50 for EUR 0.50
    pct_bps: int = 0             # e.g. 150 for 1.50%

    def compute(self, amount_minor: int) -> int:
        if amount_minor <= 0:
            return 0
        pct = (amount_minor * self.pct_bps) // 10000
        return self.flat_minor + pct


@dataclass(frozen=True)
class LimitConfig:
    """Per-driver per-currency limits."""
    currency: str
    per_day_cap_minor: int
    per_amount_cap_minor: int
    min_balance_minor: int


@dataclass(frozen=True)
class InstantPayout:
    payout_id: str
    tenant: str
    driver_id: str
    currency: str
    gross_minor: int
    fee_minor: int
    net_minor: int
    status: str = "REQUESTED"
    idempotency_key: str = ""
    settlement_key: str = ""
    requested_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    processed_at: Optional[datetime] = None
    provenance: dict = field(default_factory=dict)
    version: str = INSTANT_PAYOUT_VERSION

    def transition(self, to: str, **changes) -> "InstantPayout":
        assert_instant_transition(self.status, to)
        from dataclasses import replace
        return replace(self, status=to, **changes)


def _settlement_key(driver_id: str, currency: str,
                    window_start: datetime, window_end: datetime) -> str:
    canon = json.dumps({
        "driver": driver_id, "currency": currency,
        "start": window_start.isoformat(), "end": window_end.isoformat(),
    }, sort_keys=True)
    return "ip_" + hashlib.sha256(canon.encode()).hexdigest()[:24]


def _idem_key(driver_id: str, currency: str,
              window_start: datetime, window_end: datetime) -> str:
    return _settlement_key(driver_id, currency, window_start, window_end)


def compute_eligible(
    driver_id: str,
    currency: str,
    *,
    rides: Iterable[dict],
    already_batched_lines: Iterable[EarningLine],
    prior_instant_payouts: Iterable[InstantPayout],
) -> int:
    """Return the eligible minor-unit amount for an instant payout.

    Only finished rides (COMPLETED or INVOICED) with settlement_status SETTLED
    count.  Already-batched amounts and prior instant payouts (REQUESTED,
    PROCESSING or PAID) are subtracted so a driver is never double-paid.
    """
    eligible = 0
    for ride in rides:
        if ride.get("driver_id") != driver_id:
            continue
        if ride.get("currency") != currency:
            continue
        if ride.get("status") not in FINISHED_RIDE_STATES:
            continue
        if ride.get("settlement_status") != "SETTLED":
            continue
        eligible += int(ride.get("driver_earning_minor", 0))

    for line in already_batched_lines:
        if line.driver_id == driver_id and line.currency == currency:
            if line.kind in ("earning", "adjustment"):
                eligible -= line.amount_minor
            elif line.kind == "reversal":
                eligible += abs(line.amount_minor)

    for ip in prior_instant_payouts:
        if ip.driver_id == driver_id and ip.currency == currency:
            # a waiting request holds its money too: otherwise a request left
            # unprocessed overnight could be claimed again the next day
            if ip.status in ("REQUESTED", "PROCESSING", "PAID"):
                eligible -= ip.gross_minor
            elif ip.status == "FAILED":
                # failed payouts were compensated back — no deduction
                pass

    return max(0, eligible)


def check_limits(
    gross_minor: int,
    net_minor: int,
    currency: str,
    *,
    driver_id: str,
    limit_config: LimitConfig,
    prior_instant_payouts: Iterable[InstantPayout],
    now: Optional[datetime] = None,
) -> Optional[str]:
    """Return rejection reason or None if within limits."""
    now = now or datetime.now(timezone.utc)
    if gross_minor <= 0:
        return "amount must be positive"
    if gross_minor > limit_config.per_amount_cap_minor:
        return f"amount {gross_minor} exceeds per-amount cap {limit_config.per_amount_cap_minor}"
    if net_minor < limit_config.min_balance_minor:
        return f"net {net_minor} below minimum balance {limit_config.min_balance_minor}"
    today = now.date()
    today_total = sum(
        ip.gross_minor for ip in prior_instant_payouts
        if ip.driver_id == driver_id
        and ip.currency == currency
        and ip.status in ("PAID", "PROCESSING")
        and ip.requested_at.date() == today
    )
    if today_total + gross_minor > limit_config.per_day_cap_minor:
        return f"daily cap would be exceeded ({today_total} + {gross_minor} > {limit_config.per_day_cap_minor})"
    return None


def request_instant_payout(
    *,
    tenant: str,
    driver_id: str,
    currency: str,
    requested_gross_minor: int,
    fee_config: FeeConfig,
    limit_config: LimitConfig,
    rides: Iterable[dict],
    already_batched_lines: Iterable[EarningLine],
    prior_instant_payouts: Iterable[InstantPayout],
    now: Optional[datetime] = None,
) -> InstantPayout:
    """Create an instant payout request. Validates eligibility, fees,
    limits, and computes deterministic idempotency/settlement keys.
    """
    now = now or datetime.now(timezone.utc)
    if fee_config.currency != currency:
        raise InstantPayoutError(
            f"fee config currency {fee_config.currency!r} != {currency!r}")
    if limit_config.currency != currency:
        raise InstantPayoutError(
            f"limit config currency {limit_config.currency!r} != {currency!r}")

    eligible = compute_eligible(
        driver_id, currency,
        rides=rides,
        already_batched_lines=already_batched_lines,
        prior_instant_payouts=prior_instant_payouts)

    if requested_gross_minor > eligible:
        raise InstantPayoutError(
            f"requested {requested_gross_minor} exceeds eligible {eligible}")

    fee = fee_config.compute(requested_gross_minor)
    net = requested_gross_minor - fee
    if net < 0:
        raise InstantPayoutError(
            f"fee {fee} exceeds gross {requested_gross_minor}")

    rejection = check_limits(
        requested_gross_minor, net, currency,
        driver_id=driver_id,
        limit_config=limit_config,
        prior_instant_payouts=prior_instant_payouts,
        now=now)
    if rejection:
        raise InstantPayoutError(rejection)

    # window: whole day (daily granularity for idempotency)
    window_start = datetime.combine(now.date(), datetime.min.time(), tzinfo=timezone.utc)
    window_end = datetime.combine(now.date(), datetime.max.time().replace(microsecond=999999), tzinfo=timezone.utc)
    idem = _idem_key(driver_id, currency, window_start, window_end)
    settlement = _settlement_key(driver_id, currency, window_start, window_end)

    payout_id = "ipreq_" + hashlib.sha256(
        f"{tenant}:{driver_id}:{currency}:{now.date().isoformat()}:{requested_gross_minor}".encode()
    ).hexdigest()[:16]

    return InstantPayout(
        payout_id=payout_id,
        tenant=tenant,
        driver_id=driver_id,
        currency=currency,
        gross_minor=requested_gross_minor,
        fee_minor=fee,
        net_minor=net,
        status="REQUESTED",
        idempotency_key=idem,
        settlement_key=settlement,
        requested_at=now,
    )


def process_instant_payout(
    payout: InstantPayout,
    *,
    psp_payout_fn: Callable[[str, int, str], dict],
    fraud_check_fn: Optional[Callable[[dict], dict]] = None,
) -> InstantPayout:
    """Transition REQUESTED -> PROCESSING -> PAID/FAILED.

    fraud_check_fn receives a dict with payout metadata and returns
    {"action": "pass" | "hold" | "flag", ...}.  A hold becomes
    REJECTED; flag is recorded in provenance but does not block.
    """
    if payout.status != "REQUESTED":
        raise InstantPayoutError(
            f"can only process from REQUESTED, not {payout.status}")

    payout = payout.transition("PROCESSING", processed_at=datetime.now(timezone.utc))

    # fraud gate
    if fraud_check_fn is not None:
        try:
            fraud_result = fraud_check_fn({
                "driver_id": payout.driver_id,
                "currency": payout.currency,
                "net_minor": payout.net_minor,
                "payout_id": payout.payout_id,
            })
        except Exception:
            fraud_result = {"action": "pass", "reason": "fraud_check_error"}
        action = fraud_result.get("action", "pass")
        if action == "hold":
            return payout.transition(
                "REJECTED",
                provenance={**payout.provenance,
                            "fraud": fraud_result})
        # flag or pass: record provenance without self-transition
        payout = payout.transition(
            payout.status,
            provenance={**payout.provenance,
                        "fraud": fraud_result})

    # PSP payout
    try:
        result = psp_payout_fn(payout.driver_id, payout.net_minor, payout.currency)
    except Exception as e:
        return payout.transition(
            "FAILED",
            provenance={**payout.provenance,
                        "psp_error": str(e)})

    if not result.get("paid"):
        return payout.transition(
            "FAILED",
            provenance={**payout.provenance,
                        "psp_result": result})

    return payout.transition(
        "PAID",
        provenance={**payout.provenance,
                    "psp_reference": result.get("reference", "")})


def compensate_failed(payout: InstantPayout) -> InstantPayout:
    """On FAILED, return the held amount to accrual by creating a
    compensation record.  The returned payout has provenance updated.
    """
    if payout.status != "FAILED":
        raise InstantPayoutError(
            f"can only compensate FAILED, not {payout.status}")
    return payout.transition(
        payout.status,
        provenance={**payout.provenance, "compensated": True})


def batch_adjustment_for_instant(
    payout: InstantPayout,
) -> EarningLine:
    """Return a negative adjustment EarningLine that appears in the
    next weekly batch so the driver's batch total stays penny-exact.
    """
    return EarningLine(
        ride_id=payout.payout_id,
        driver_id=payout.driver_id,
        amount_minor=-payout.gross_minor,
        currency=payout.currency,
        earned_at=payout.requested_at,
        kind="adjustment",
    )
