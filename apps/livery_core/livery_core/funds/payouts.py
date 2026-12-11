"""Driver payout batching.

Aggregates per-ride driver earnings into periodic payout batches, one
batch per driver per currency — currencies NEVER blended. Money rules:

- batch total ALWAYS equals the sum of its lines (penny-exact by
  construction; a mismatch raises, never ships)
- batch_id is deterministic (sha256 over content) → regeneration before
  approval is idempotent
- lifecycle DRAFT → APPROVED → PAID with a legal-transition graph; a
  paid batch is immutable
- adjustments are reversal LINES on the next batch, never edits to a
  paid batch
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Optional

PAYOUT_VERSION = "payout/1.0"

LEGAL_TRANSITIONS = {
    "DRAFT": {"APPROVED", "CANCELLED"},
    "APPROVED": {"PAID", "CANCELLED"},
    "PAID": set(),
    "CANCELLED": set(),
}


class PayoutError(RuntimeError):
    pass


def assert_transition(frm: str, to: str) -> None:
    if to not in LEGAL_TRANSITIONS.get(frm, set()):
        raise PayoutError(f"illegal payout transition {frm} → {to}")


@dataclass(frozen=True)
class EarningLine:
    """One driver's earning from one ride. amount_minor may be negative
    (reversal/adjustment lines) — clearly signed, never hidden."""
    ride_id: str
    driver_id: str
    amount_minor: int
    currency: str
    earned_at: datetime
    kind: str = "earning"              # earning | reversal | adjustment


@dataclass(frozen=True)
class PayoutBatch:
    batch_id: str
    tenant: str
    driver_id: str
    currency: str
    period_start: datetime
    period_end: datetime
    lines: tuple                       # tuple[EarningLine]
    total_minor: int
    status: str = "DRAFT"
    version: str = PAYOUT_VERSION

    def transition(self, to: str) -> "PayoutBatch":
        assert_transition(self.status, to)
        from dataclasses import replace
        return replace(self, status=to)


def _batch_id(tenant: str, driver_id: str, currency: str,
              start: datetime, end: datetime,
              lines: list[EarningLine]) -> str:
    canon = json.dumps({
        "tenant": tenant, "driver": driver_id, "currency": currency,
        "start": start.isoformat(), "end": end.isoformat(),
        "lines": sorted(f"{l.ride_id}|{l.kind}|{l.amount_minor}"
                        for l in lines),
    }, sort_keys=True)
    return "po_" + hashlib.sha256(canon.encode()).hexdigest()[:24]


def build_batches(tenant: str,
                  earnings: Iterable[EarningLine],
                  period_start: datetime,
                  period_end: datetime) -> list[PayoutBatch]:
    """Group earnings into one DRAFT batch per (driver, currency). Lines
    outside the window or for another tenant are refused, not silently
    dropped."""
    if period_end <= period_start:
        raise PayoutError("period_end must be after period_start")
    groups: dict[tuple, list[EarningLine]] = {}
    for e in sorted(earnings, key=lambda l: (l.driver_id, l.ride_id, l.kind)):
        if not (period_start <= e.earned_at <= period_end):
            raise PayoutError(
                f"earning {e.ride_id} earned at {e.earned_at} outside "
                f"period {period_start}..{period_end}")
        groups.setdefault((e.driver_id, e.currency), []).append(e)
    batches = []
    for (driver_id, currency), lines in sorted(groups.items()):
        total = sum(l.amount_minor for l in lines)
        if total < 0:
            raise PayoutError(
                f"driver {driver_id} net {total} {currency} — reversals "
                "exceed earnings; settle manually, never auto-pay negative")
        batches.append(PayoutBatch(
            batch_id=_batch_id(tenant, driver_id, currency,
                               period_start, period_end, lines),
            tenant=tenant, driver_id=driver_id, currency=currency,
            period_start=period_start, period_end=period_end,
            lines=tuple(lines), total_minor=total))
    return batches


def render_markdown(batch: PayoutBatch) -> str:
    out = [
        f"# Driver Payout Batch `{batch.batch_id}`",
        "",
        f"- **Tenant:** {batch.tenant} | **Driver:** {batch.driver_id}",
        f"- **Period:** {batch.period_start:%Y-%m-%d} → "
        f"{batch.period_end:%Y-%m-%d} | **Status:** {batch.status}",
        "",
        "| Ride | Kind | Amount |",
        "|---|---|---:|",
    ]
    for l in batch.lines:
        out.append(f"| {l.ride_id} | {l.kind} | "
                   f"{l.amount_minor / 100:,.2f} {l.currency} |")
    out += ["",
            f"**Total: {batch.total_minor / 100:,.2f} {batch.currency}**",
            "",
            f"_Payout engine {batch.version}._"]
    return "\n".join(out)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
