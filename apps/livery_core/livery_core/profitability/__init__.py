"""Profitability engine (Phase 93) — DDPortugal BRD §5.9 P0 gap closure.

FIN-02: booking-linked, categorized cost ledger with evidence and
        approval status.
FIN-03: documented contribution formula, consistent for every booking.
FIN-04: configurable overhead/vehicle operating-cost allocation,
        direct costs always distinguishable from allocated costs.

Platform rules carried over:
- Money is integer minor units; a cost or revenue in a currency that
  disagrees with the booking currency is REFUSED — never converted.
- The formula is data (ContributionPolicy), not folklore: the BRD §6
  requires DDPortugal sign-off on which categories are included, so the
  policy is an explicit, versioned object and every result carries the
  policy version used.
- Costs move draft → approved → locked. Only approved costs enter the
  formula. Every state change records actor, time and reason (FIN-09).
"""
from .costs import (  # noqa: F401
    COST_CATEGORIES, CostEntry, CostError, CostLedger,
)
from .contribution import (  # noqa: F401
    BookingContribution, ContributionPolicy, contribution_for_booking,
)
from .allocation import (  # noqa: F401
    AllocationError, AllocationMethod, OverheadPool, allocate_overheads,
)
