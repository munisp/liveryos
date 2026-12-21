"""FIN-03: contribution formula — documented, versioned, consistent.

    contribution = revenue_minor
                 - commission_minor      (partner demand commission)
                 - discounts_minor
                 - direct_costs_minor    (approved CostLedger entries)
                 - allocated_minor       (from allocation.py, shown apart)

    margin_pct   = contribution / revenue * 100   (revenue > 0 only)

The ContributionPolicy is the DDPortugal-signed-off object (BRD §6):
which cost categories count as direct, and the policy version. Every
BookingContribution carries policy_version so a number produced under
an old policy is never confused with a current one.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP

from .costs import CostEntry


class ContributionError(ValueError):
    pass


@dataclass(frozen=True)
class ContributionPolicy:
    version: str                                  # e.g. "ddpt-2026-01"
    direct_categories: frozenset[str] = frozenset({
        "driver", "fuel", "tolls", "parking", "supplier", "waiting_time",
    })
    # documented choice (BRD §6): commission is computed on the gross
    # before discounts unless DDPortugal signs off otherwise.
    commission_base: str = "gross_before_discount"  # or "net_after_discount"

    def __post_init__(self):
        if self.commission_base not in ("gross_before_discount",
                                        "net_after_discount"):
            raise ContributionError(
                f"unknown commission base {self.commission_base!r}")


@dataclass(frozen=True)
class BookingContribution:
    booking_ref: str
    currency: str
    revenue_minor: int
    commission_minor: int
    discounts_minor: int
    direct_costs_minor: int
    allocated_minor: int
    contribution_minor: int
    margin_pct: Decimal
    policy_version: str
    cost_breakdown: tuple[tuple[str, int], ...] = field(default_factory=tuple)
    caveats: tuple[str, ...] = field(default_factory=tuple)


def contribution_for_booking(
    *, booking_ref: str, currency: str,
    revenue_minor: int,
    commission_minor: int = 0,
    discounts_minor: int = 0,
    approved_costs: list[CostEntry],
    allocated_minor: int = 0,
    policy: ContributionPolicy,
) -> BookingContribution:
    for label, v in (("revenue", revenue_minor),
                     ("commission", commission_minor),
                     ("discounts", discounts_minor),
                     ("allocated", allocated_minor)):
        if not isinstance(v, int) or v < 0:
            raise ContributionError(f"{label} must be non-negative minor units")
    for c in approved_costs:
        if c.currency != currency.upper():
            raise ContributionError(
                f"cost {c.entry_id} currency {c.currency} != booking "
                f"{currency} — refusing to blend")
        if c.category not in policy.direct_categories:
            raise ContributionError(
                f"category {c.category!r} is not a direct cost under "
                f"policy {policy.version} — allocate it instead")
    direct = sum(c.amount_minor for c in approved_costs)
    caveats = []
    if revenue_minor == 0:
        margin = Decimal("0")
        caveats.append("zero revenue — margin undefined, reported as 0")
    else:
        margin = (Decimal(revenue_minor - commission_minor - discounts_minor
                          - direct - allocated_minor)
                  / Decimal(revenue_minor) * 100
                  ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    breakdown = {}
    for c in approved_costs:
        breakdown[c.category] = breakdown.get(c.category, 0) + c.amount_minor
    return BookingContribution(
        booking_ref=booking_ref, currency=currency.upper(),
        revenue_minor=revenue_minor,
        commission_minor=commission_minor,
        discounts_minor=discounts_minor,
        direct_costs_minor=direct,
        allocated_minor=allocated_minor,
        contribution_minor=(revenue_minor - commission_minor
                            - discounts_minor - direct - allocated_minor),
        margin_pct=margin,
        policy_version=policy.version,
        cost_breakdown=tuple(sorted(breakdown.items())),
        caveats=tuple(caveats),
    )
