"""FIN-04: overhead / vehicle operating-cost allocation.

An OverheadPool holds period costs that are NOT directly attributable
to one booking (vehicle lease, insurance, dispatcher salary share...).
allocate_overheads() distributes a pool across the period's bookings by
a documented method:

- PER_BOOKING: equal share per booking.
- PER_HOUR:    weighted by booked hours per booking.
- PER_KM:      weighted by recorded distance per booking.

Rounding: the largest-remainder method, so the sum of allocations equals
the pool EXACTLY — no pennies vanish into the algorithm. The returned
Allocations keep allocated costs strictly separate from direct costs
(FIN-04: "direct costs remain distinguishable from allocated costs").
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class AllocationError(ValueError):
    pass


class AllocationMethod(str, Enum):
    PER_BOOKING = "per_booking"
    PER_HOUR = "per_hour"
    PER_KM = "per_km"


@dataclass(frozen=True)
class OverheadPool:
    label: str
    amount_minor: int
    currency: str
    period: str                     # e.g. "2027-04" — documentation only

    def __post_init__(self):
        if not isinstance(self.amount_minor, int) or self.amount_minor < 0:
            raise AllocationError("pool must be non-negative minor units")
        object.__setattr__(self, "currency", self.currency.upper())


@dataclass(frozen=True)
class Allocation:
    booking_ref: str
    amount_minor: int


def allocate_overheads(pool: OverheadPool,
                       bookings: list[dict],
                       method: AllocationMethod) -> list[Allocation]:
    """bookings: [{"ref": str, "hours": float, "km": float}] for the pool's
    period, in the pool's currency (caller's responsibility — a EUR pool
    must never be allocated onto NGN bookings)."""
    method = AllocationMethod(method)
    if not bookings:
        raise AllocationError("no bookings in period — cannot allocate")
    if method == AllocationMethod.PER_BOOKING:
        weights = {b["ref"]: 1.0 for b in bookings}
    elif method == AllocationMethod.PER_HOUR:
        weights = {b["ref"]: float(b.get("hours") or 0) for b in bookings}
    else:
        weights = {b["ref"]: float(b.get("km") or 0) for b in bookings}
    if any(w < 0 for w in weights.values()):
        raise AllocationError("negative weight")
    total_w = sum(weights.values())
    if total_w <= 0:
        raise AllocationError(
            f"all weights are zero for {method.value} — record actuals "
            "first or use per_booking")
    # largest remainder: exact shares, floor, then distribute pennies by
    # remainder (ties → booking ref order for determinism).
    exact = {r: pool.amount_minor * w / total_w
             for r, w in weights.items()}
    floored = {r: int(v) for r, v in exact.items()}
    remainder = pool.amount_minor - sum(floored.values())
    order = sorted(weights, key=lambda r: (-(exact[r] - floored[r]), r))
    for r in order[:remainder]:
        floored[r] += 1
    return [Allocation(booking_ref=r, amount_minor=floored[r])
            for r in sorted(weights)]
