"""Billing-close wiring (Phase 105) — connects the profitability engine
(Phase 93) to the ride lifecycle: when a ride reaches INVOICED, close it
financially and emit the projection row the BI views (020) read.

DDPortugal BRD: FIN-03/FIN-05 + KPI-03/04/05 — contribution stops being
a computed-on-demand number and becomes a recorded, auditable fact with
the policy version that produced it.

Rules:
- A ride is closable only from COMPLETED or INVOICED — the dispatch
  state graph (livery_ride.LEGAL_TRANSITIONS) is respected; closing a
  QUOTED/EN_ROUTE ride is refused.
- Closing is idempotent on booking_ref: a second close with the same
  inputs returns the same projection; a second close with DIFFERENT
  inputs is a conflict, never a silent overwrite.
- The projection row matches bi/sql/020 livery_booking_contribution
  exactly — the schema is the contract and a test enforces it.
- Money: one currency per booking, never converted.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from .contribution import ContributionPolicy, contribution_for_booking
from .costs import CostLedger

CLOSABLE_STATUSES = frozenset({"COMPLETED", "INVOICED"})

PROJECTION_COLUMNS = (
    "tenant", "booking_ref", "closed_on", "currency",
    "revenue_minor", "commission_minor", "discounts_minor",
    "direct_costs_minor", "allocated_minor", "contribution_minor",
    "margin_pct", "policy_version", "partner_ref", "channel",
    "demand_origin", "vehicle_ref", "chauffeur_ref",
)


class CloseError(ValueError):
    pass


@dataclass(frozen=True)
class RideSnapshot:
    """The billing-relevant fields of a Livery Ride at close time."""
    booking_ref: str
    status: str
    currency: str
    final_minor: int
    tenant: str = ""
    commission_minor: int = 0
    discounts_minor: int = 0
    partner_ref: str = ""
    channel: str = ""
    demand_origin: str = "unknown"
    vehicle_ref: str = ""
    chauffeur_ref: str = ""


class BillingCloser:
    def __init__(self, *, ledger: CostLedger,
                 policy: ContributionPolicy) -> None:
        self.ledger = ledger
        self.policy = policy
        self._closed: dict[str, dict] = {}

    def close(self, ride: RideSnapshot, *, allocated_minor: int = 0,
              closed_on: date) -> dict:
        if ride.status not in CLOSABLE_STATUSES:
            raise CloseError(
                f"ride {ride.booking_ref} is {ride.status} — billing "
                "close requires COMPLETED or INVOICED")
        if not isinstance(ride.final_minor, int) or ride.final_minor < 0:
            raise CloseError("final revenue must be integer minor units")
        existing = self._closed.get(ride.booking_ref)
        if existing is not None:
            recomputed = self._peek(ride, allocated_minor, closed_on)
            if existing == recomputed:
                return existing
            raise CloseError(
                f"{ride.booking_ref} already closed with different "
                "inputs — refusing to overwrite a closed booking")
        row = self._peek(ride, allocated_minor, closed_on)
        self._closed[ride.booking_ref] = row
        return row

    def _peek(self, ride: RideSnapshot, allocated_minor: int,
              closed_on: date) -> dict:
        costs = self.ledger.approved_for_booking(ride.booking_ref,
                                                 ride.currency)
        contrib = contribution_for_booking(
            booking_ref=ride.booking_ref, currency=ride.currency,
            revenue_minor=ride.final_minor,
            commission_minor=ride.commission_minor,
            discounts_minor=ride.discounts_minor,
            approved_costs=costs,
            allocated_minor=allocated_minor,
            policy=self.policy)
        return {
            "tenant": ride.tenant,
            "booking_ref": ride.booking_ref,
            "closed_on": closed_on.isoformat(),
            "currency": ride.currency,
            "revenue_minor": contrib.revenue_minor,
            "commission_minor": contrib.commission_minor,
            "discounts_minor": contrib.discounts_minor,
            "direct_costs_minor": contrib.direct_costs_minor,
            "allocated_minor": contrib.allocated_minor,
            "contribution_minor": contrib.contribution_minor,
            "margin_pct": str(contrib.margin_pct),
            "policy_version": contrib.policy_version,
            "partner_ref": ride.partner_ref,
            "channel": ride.channel,
            "demand_origin": ride.demand_origin,
            "vehicle_ref": ride.vehicle_ref,
            "chauffeur_ref": ride.chauffeur_ref,
        }

    def projection_rows(self) -> list[dict]:
        return [self._closed[k] for k in sorted(self._closed)]
