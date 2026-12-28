"""DDPortugal integration facade (Phase 108) — one path, all scenarios.

Until now the DDPortugal engines shipped as tested modules. This facade
wires them into the single operational flow the BRD describes, the same
way the rest of the platform is integrated:

    enquiry → dedupe gate → quote (rate engine)
    → partner policy + attribution → confirm booking
    → assignment (conflict + schedule checks)
    → chauffeur milestones → tracking links (issued/revoked)
    → completion → actuals capture → billing close → BI projection
    | cancellation at any point → policy charge, recorded with reason

Every BRD scenario in tests/test_integration_scenarios.py runs through
THIS service — proving the features are integrated, not just present.

Honesty rules carry through: money stays integer minor units in one
currency; unwired transports raise; overrides require actor + reason.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Optional

from .attribution import attribute_booking, commission_eligible
from .dedupe import Enquiry
from .dedupe_gate import GateResult, GateVerdict, dedupe_gate
from .dispatch.actuals import Milestone, Position, compute_actuals
from .dispatch.cancellation import (
    CancellationCharge, CancellationPolicy, Outcome, charge_for)
from .dispatch.conflicts import (
    AssignmentWindow, Mode, ShiftWindow, check_schedule, detect_conflicts)
from .geo.share_links import Audience, LinkRegistry
from .partner_policy import PartnerPolicy, check_booking
from .profitability import ContributionPolicy, CostLedger
from .profitability.close import BillingCloser, RideSnapshot


class IntegrationError(ValueError):
    pass


class BookingState(str, Enum):
    QUOTED = "QUOTED"
    CONFIRMED = "CONFIRMED"
    ASSIGNED = "ASSIGNED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    NO_SHOW = "NO_SHOW"


@dataclass
class IntBooking:
    ref: str
    customer: str
    phone: str
    service: str
    pickup_at: datetime
    currency: str
    price_minor: int
    state: BookingState = BookingState.QUOTED
    partner_ref: str = ""
    channel: str = "website"
    demand_origin: str = "unknown"
    commission_minor: int = 0
    vehicle_ref: str = ""
    chauffeur_ref: str = ""
    dedupe_flag: str = ""
    milestones: list = field(default_factory=list)
    positions: list = field(default_factory=list)


@dataclass(frozen=True)
class ConfirmResult:
    booking: IntBooking
    attribution: object
    commission_eligible: bool
    commission_reason: str


class OpsService:
    """The integrated operational facade."""

    def __init__(self, *, ledger: CostLedger,
                 contribution_policy: ContributionPolicy,
                 cancellation_policy: CancellationPolicy,
                 partner_policies: Optional[dict[str, PartnerPolicy]] = None,
                 link_registry: Optional[LinkRegistry] = None,
                 buffer_minutes: int = 30,
                 conflict_mode: Mode = Mode.WARN,
                 commission_bps: int = 1000) -> None:
        if not 0 <= commission_bps <= 10_000:
            raise ValueError("commission_bps must be in [0, 10000]")
        self.commission_bps = commission_bps  # §6 signed-off policy value
                                              # (1000 = 10% revenue share,
                                              #  monetization decision
                                              #  2026-11-27; configurable
                                              #  per deployment)
        self.closer = BillingCloser(ledger=ledger,
                                    policy=contribution_policy)
        self.ledger = ledger
        self.cancellation_policy = cancellation_policy
        self.partner_policies = partner_policies or {}
        self.links = link_registry or LinkRegistry()
        self.buffer = buffer_minutes
        self.mode = conflict_mode
        self.bookings: dict[str, IntBooking] = {}
        self.enquiries: list[Enquiry] = []
        self.assignments: list[AssignmentWindow] = []
        self.shifts: list[ShiftWindow] = []
        self.cancellation_charges: list[CancellationCharge] = []
        self.go_live = datetime(2027, 1, 1,
                                tzinfo=self._tz(contribution_policy))

    @staticmethod
    def _tz(policy):
        from datetime import timezone
        return timezone.utc

    # ---------------------------------------------------------- intake
    def intake(self, *, ref: str, customer: str, phone: str,
               service: str, pickup_at: datetime, currency: str,
               price_minor: int, channel: str = "website",
               partner_ref: str = "") -> tuple[IntBooking, GateResult]:
        """CHN-01/03/04: one intake for every channel, dedupe-gated."""
        if price_minor < 0:
            raise IntegrationError("price must be non-negative minor units")
        enq = Enquiry(ref=ref, customer_name=customer, phone=phone,
                      pickup_at=pickup_at, service=service)
        gate = dedupe_gate(enq, self.enquiries)
        if gate.verdict == GateVerdict.BLOCK:
            raise IntegrationError(f"intake blocked: {gate.reason}")
        self.enquiries.append(enq)
        b = IntBooking(ref=ref, customer=customer, phone=phone,
                       service=service, pickup_at=pickup_at,
                       currency=currency.upper(), price_minor=price_minor,
                       channel=channel, partner_ref=partner_ref,
                       dedupe_flag=(gate.reason
                                    if gate.verdict == GateVerdict.WARN
                                    else ""))
        self.bookings[ref] = b
        return b, gate

    # ---------------------------------------------------------- confirm
    def confirm(self, ref: str, *, now: datetime) -> ConfirmResult:
        """PRT-03/04/05 + §6: policy check, attribution, commission."""
        b = self._need(ref, {BookingState.QUOTED})
        if b.partner_ref:
            policy = self.partner_policies.get(b.partner_ref)
            if policy is None:
                raise IntegrationError(
                    f"no policy for partner {b.partner_ref!r}")
            decision = check_booking(
                policy, service=b.service, pickup_at=b.pickup_at,
                now=now, amount_minor=b.price_minor)
            if not decision.allowed:
                raise IntegrationError(
                    f"partner policy blocked: {'; '.join(decision.blockers)}")
        attr = attribute_booking(
            booking_ref=ref, channel=b.channel,
            platform_go_live=self.go_live,
            partner_ref=b.partner_ref)
        eligible, reason = commission_eligible(attr)
        b.demand_origin = attr.origin.value
        b.commission_minor = (b.price_minor * self.commission_bps // 10_000
                              if eligible else 0)
        b.state = BookingState.CONFIRMED
        return ConfirmResult(b, attr, eligible, reason)

    # ---------------------------------------------------------- assign
    def assign(self, ref: str, *, chauffeur_ref: str, vehicle_ref: str,
               start: datetime, end: datetime,
               now: datetime) -> list:
        """DSP-02/03: conflict + schedule checks before assignment."""
        b = self._need(ref, {BookingState.CONFIRMED})
        window = AssignmentWindow(ref, chauffeur_ref, start, end)
        conflicts = detect_conflicts(window, self.assignments,
                                     buffer_minutes=self.buffer,
                                     mode=self.mode)
        conflicts += check_schedule(
            AssignmentWindow(ref, chauffeur_ref, start, end), self.shifts)
        b.vehicle_ref, b.chauffeur_ref = vehicle_ref, chauffeur_ref
        b.state = BookingState.ASSIGNED
        self.assignments.append(window)
        return conflicts        # warnings returned for dispatcher review

    # ----------------------------------------------------- milestones
    def milestone(self, ref: str, kind: str, at: datetime,
                  position: Optional[Position] = None) -> None:
        b = self._need(ref, {BookingState.ASSIGNED, BookingState.IN_PROGRESS,
                             BookingState.CONFIRMED})
        b.milestones.append(Milestone(kind, at))
        if position is not None:
            b.positions.append(position)
        if kind == "onboard":
            b.state = BookingState.IN_PROGRESS

    # -------------------------------------------------- tracking link
    def issue_tracking_link(self, ref: str, *, audience: Audience,
                            purpose: str, now: datetime):
        b = self._need(ref, {BookingState.ASSIGNED,
                             BookingState.IN_PROGRESS})
        return self.links.issue(booking_ref=ref, audience=audience,
                                purpose=purpose, trip_start=b.pickup_at,
                                now=now)

    # -------------------------------------------------------- complete
    def complete(self, ref: str, *, at: datetime,
                 allocated_minor: int = 0) -> dict:
        """DSP-08 + FIN-03/05 + TRK-04: actuals, close, revoke links."""
        b = self._need(ref, {BookingState.IN_PROGRESS,
                             BookingState.ASSIGNED})
        b.milestones.append(Milestone("completed", at))
        b.state = BookingState.COMPLETED
        revoked = self.links.on_trip_completed(ref, at=at)
        actuals = compute_actuals(ref, b.milestones, b.positions)
        row = self.closer.close(
            RideSnapshot(
                booking_ref=ref, status="INVOICED", currency=b.currency,
                final_minor=b.price_minor, tenant="ddportugal",
                commission_minor=b.commission_minor,
                partner_ref=b.partner_ref, channel=b.channel,
                demand_origin=b.demand_origin,
                vehicle_ref=b.vehicle_ref,
                chauffeur_ref=b.chauffeur_ref),
            allocated_minor=allocated_minor, closed_on=at.date())
        return {"actuals": actuals, "projection": row,
                "links_revoked": revoked}

    # --------------------------------------------------------- cancel
    def cancel(self, ref: str, *, at: datetime,
               no_show: bool = False) -> CancellationCharge:
        b = self._need(ref, {BookingState.QUOTED, BookingState.CONFIRMED,
                             BookingState.ASSIGNED})
        charge = charge_for(
            self.cancellation_policy, price_minor=b.price_minor,
            pickup_at=b.pickup_at, cancelled_at=at,
            outcome=Outcome.NO_SHOW if no_show else Outcome.CANCELLED)
        b.state = BookingState.NO_SHOW if no_show else BookingState.CANCELLED
        self.cancellation_charges.append(charge)
        self.links.on_trip_completed(ref, at=at)   # links die either way
        return charge

    # --------------------------------------------------------- helper
    def _need(self, ref: str, states: set) -> IntBooking:
        b = self.bookings.get(ref)
        if b is None:
            raise IntegrationError(f"unknown booking {ref!r}")
        if b.state not in states:
            raise IntegrationError(
                f"booking {ref} is {b.state.value}; expected "
                f"one of {sorted(s.value for s in states)}")
        return b
