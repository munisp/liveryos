"""Cancellation & no-show fee policies (Phase 98) — DDPortugal BRD BKG-08.

The policy is VISIBLE to authorised users and the applicable fee is
RECORDED with the cancellation — both are BRD acceptance criteria.

Policy shape (DDPortugal-configured per §6 sign-off):
- free cancellation until `free_until_hours` before pickup;
- after that: flat fee or percentage of the booking price;
- no-show is a separate, usually harsher, value;
- a fee never exceeds the booking price, and never goes negative.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum


class CancellationError(ValueError):
    pass


class FeeType(str, Enum):
    NONE = "none"
    FLAT = "flat"
    PERCENT = "percent"


class Outcome(str, Enum):
    CANCELLED = "cancelled"
    NO_SHOW = "no_show"


@dataclass(frozen=True)
class CancellationPolicy:
    name: str
    free_until_hours: int = 24
    late_fee_type: FeeType = FeeType.NONE
    late_fee_value: int = 0          # minor units (flat) or basis points
    no_show_fee_type: FeeType = FeeType.PERCENT
    no_show_fee_value: int = 10000   # default: 100% — documented default

    def __post_init__(self):
        if self.free_until_hours < 0:
            raise CancellationError("free window must be >= 0")
        for ft, val, label in (
                (FeeType(self.late_fee_type), self.late_fee_value, "late"),
                (FeeType(self.no_show_fee_type), self.no_show_fee_value,
                 "no-show")):
            if ft == FeeType.PERCENT and not 0 <= val <= 10000:
                raise CancellationError(f"{label} percent must be 0..10000 bp")
            if ft == FeeType.FLAT and val < 0:
                raise CancellationError(f"{label} flat fee must be >= 0")

    def describe(self) -> str:
        def part(ft, val):
            ft = FeeType(ft)
            return {"none": "no fee", "flat": f"{val} minor units",
                    "percent": f"{Decimal(val) / 100}%"}.get(ft.value, "?")
        return (f"{self.name}: free cancellation until "
                f"{self.free_until_hours}h before pickup; later "
                f"{part(self.late_fee_type, self.late_fee_value)}; "
                f"no-show {part(self.no_show_fee_type, self.no_show_fee_value)}")


@dataclass(frozen=True)
class CancellationCharge:
    outcome: Outcome
    fee_minor: int
    reason: str
    policy_name: str


def charge_for(policy: CancellationPolicy, *, price_minor: int,
               pickup_at: datetime, cancelled_at: datetime,
               outcome: Outcome) -> CancellationCharge:
    if not isinstance(price_minor, int) or price_minor < 0:
        raise CancellationError("price must be non-negative minor units")
    outcome = Outcome(outcome)
    if outcome == Outcome.NO_SHOW:
        ft, val = FeeType(policy.no_show_fee_type), policy.no_show_fee_value
        reason = "no-show fee applies"
    else:
        free_before = pickup_at - timedelta(hours=policy.free_until_hours)
        if cancelled_at <= free_before:
            return CancellationCharge(
                outcome, 0,
                f"cancelled more than {policy.free_until_hours}h before "
                "pickup — free window", policy.name)
        ft, val = FeeType(policy.late_fee_type), policy.late_fee_value
        reason = (f"cancelled inside {policy.free_until_hours}h "
                  "window — late fee applies")
    if ft == FeeType.NONE:
        fee = 0
    elif ft == FeeType.FLAT:
        fee = val
    else:
        fee = int((Decimal(price_minor) * val / 10000)
                  .quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return CancellationCharge(outcome, min(fee, price_minor), reason,
                              policy.name)
