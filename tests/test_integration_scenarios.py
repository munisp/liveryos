"""Phase 108 — integrated BRD scenario suite.

Every scenario runs through the OpsService facade — proof that the
DDPortugal features are integrated into one operational path, covering
the full §4 workflow matrix of the BRD.
"""
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.dedupe_gate import GateVerdict  # noqa: E402
from livery_core.dispatch.actuals import Position  # noqa: E402
from livery_core.dispatch.cancellation import (  # noqa: E402
    CancellationPolicy, FeeType)
from livery_core.dispatch.conflicts import ConflictKind, ShiftWindow  # noqa: E402
from livery_core.geo.share_links import Audience, LinkError  # noqa: E402
from livery_core.integration import (  # noqa: E402
    BookingState, IntegrationError, OpsService)
from livery_core.partner_policy import PartnerPolicy  # noqa: E402
from livery_core.profitability import ContributionPolicy, CostLedger  # noqa: E402

T0 = datetime(2027, 11, 16, 10, 0, tzinfo=timezone.utc)   # Monday
PICKUP = T0 + timedelta(days=2)


@pytest.fixture
def svc():
    ledger = CostLedger()
    return OpsService(
        ledger=ledger,
        contribution_policy=ContributionPolicy(version="ddpt-2026-01"),
        cancellation_policy=CancellationPolicy(
            name="std", free_until_hours=24,
            late_fee_type=FeeType.PERCENT, late_fee_value=5000,
            no_show_fee_type=FeeType.PERCENT, no_show_fee_value=10000),
        partner_policies={
            "HOTEL-RITZ": PartnerPolicy(
                partner_ref="HOTEL-RITZ",
                allowed_services=frozenset({"airport transfer"}),
                booking_cutoff_minutes=120,
                credit_limit_minor=100000)})


def _book(svc, ref="B1", **kw):
    kw.setdefault("customer", "Rui Costa")
    kw.setdefault("phone", "+351912345678")
    kw.setdefault("service", "airport transfer")
    kw.setdefault("pickup_at", PICKUP)
    kw.setdefault("currency", "EUR")
    kw.setdefault("price_minor", 8500)
    return svc.intake(ref=ref, **kw)[0]


class TestScenario01WebsiteBookingEndToEnd:
    """§4.1 + §4.2: enquiry → quote → confirm → assign → milestones →
    tracking → completion → actuals + contribution projection."""

    def test_full_arc(self, svc):
        b = _book(svc)
        res = svc.confirm("B1", now=T0)
        assert res.commission_eligible          # website = platform demand
        assert b.demand_origin == "platform_generated"
        conflicts = svc.assign("B1", chauffeur_ref="drv-1",
                               vehicle_ref="12-AB-34",
                               start=PICKUP - timedelta(minutes=30),
                               end=PICKUP + timedelta(hours=1), now=T0)
        assert conflicts == []
        raw, link = svc.issue_tracking_link(
            "B1", audience=Audience.PASSENGER,
            purpose="live trip tracking", now=T0)
        for kind, mins, lat, lng in [
                ("en_route", -20, 38.72, -9.14),
                ("at_pickup", 0, 38.7223, -9.1393),
                ("onboard", 10, 38.73, -9.15)]:
            svc.milestone("B1", kind, PICKUP + timedelta(minutes=mins),
                          position=Position(lat, lng,
                                            PICKUP + timedelta(minutes=mins)))
        svc.ledger.record(actor="ops", at=T0, booking_ref="B1",
                          category="driver", amount_minor=3000,
                          currency="EUR")
        e = next(x for x in svc.ledger._entries.values())
        svc.ledger.approve(e.entry_id, actor="fin", reason="ok", at=T0)
        out = svc.complete("B1", at=PICKUP + timedelta(hours=1))
        assert out["links_revoked"] == 1
        with pytest.raises(LinkError):
            link.validate(raw, PICKUP + timedelta(hours=2))
        row = out["projection"]
        assert row["direct_costs_minor"] == 3000
        assert row["contribution_minor"] == \
            8500 - b.commission_minor - 3000
        assert row["policy_version"] == "ddpt-2026-01"
        assert out["actuals"].completed_at is not None


class TestScenario02PartnerAccountBooking:
    """§4.3: partner rate/terms, credit limit, cutoff, attribution."""

    def test_policy_enforced_and_attributed(self, svc):
        b = _book(svc, ref="B2", partner_ref="HOTEL-RITZ",
                  channel="partner_portal")
        res = svc.confirm("B2", now=T0)
        assert b.demand_origin == "partner_referred"
        assert res.commission_eligible

    def test_restricted_service_blocked(self, svc):
        _book(svc, ref="B3", partner_ref="HOTEL-RITZ",
              service="yacht tour")
        with pytest.raises(IntegrationError, match="permitted services"):
            svc.confirm("B3", now=T0)

    def test_credit_limit_blocked(self, svc):
        _book(svc, ref="B4", partner_ref="HOTEL-RITZ",
              price_minor=200000)
        with pytest.raises(IntegrationError, match="credit limit"):
            svc.confirm("B4", now=T0)

    def test_inside_cutoff_blocked(self, svc):
        _book(svc, ref="B5", partner_ref="HOTEL-RITZ",
              pickup_at=T0 + timedelta(hours=1))
        with pytest.raises(IntegrationError, match="cut-off"):
            svc.confirm("B5", now=T0)


class TestScenario03Duplicates:
    """CHN-04: likely duplicates are flagged, never silently merged."""

    def test_warn_flag_carried_on_booking(self, svc):
        _book(svc, ref="B6")
        b2, gate = svc.intake(ref="B7", customer="Rui Costa",
                              phone="912345678", service="airport transfer",
                              pickup_at=PICKUP + timedelta(hours=1),
                              currency="EUR", price_minor=8500)
        assert gate.verdict == GateVerdict.WARN
        assert b2.dedupe_flag


class TestScenario04CancellationFees:
    """BKG-08: free window, late fee, no-show full fee."""

    def test_free_cancellation(self, svc):
        _book(svc, ref="B8")
        svc.confirm("B8", now=T0)
        charge = svc.cancel("B8", at=T0)   # 48h before pickup
        assert charge.fee_minor == 0

    def test_late_cancellation_fee(self, svc):
        _book(svc, ref="B9")
        svc.confirm("B9", now=T0)
        charge = svc.cancel("B9", at=PICKUP - timedelta(hours=12))
        assert charge.fee_minor == 4250    # 50% of 8500

    def test_no_show_full_fee(self, svc):
        _book(svc, ref="B10")
        svc.confirm("B10", now=T0)
        charge = svc.cancel("B10", at=PICKUP, no_show=True)
        assert charge.fee_minor == 8500


class TestScenario05AssignmentConflicts:
    """DSP-03: overlap and buffer warnings surface for dispatcher review."""

    def test_overlap_flagged(self, svc):
        _book(svc, ref="B11"); svc.confirm("B11", now=T0)
        svc.assign("B11", chauffeur_ref="drv-1", vehicle_ref="V1",
                   start=PICKUP, end=PICKUP + timedelta(hours=1), now=T0)
        _book(svc, ref="B12"); svc.confirm("B12", now=T0)
        conflicts = svc.assign(
            "B12", chauffeur_ref="drv-1", vehicle_ref="V1",
            start=PICKUP + timedelta(minutes=30),
            end=PICKUP + timedelta(hours=2), now=T0)
        assert any(c.kind == ConflictKind.OVERLAP for c in conflicts)


class TestScenario06CurrencyDiscipline:
    """§money: one currency per booking; ledger refuses blends."""

    def test_mixed_currency_cost_refused(self, svc):
        _book(svc, ref="B13")
        svc.confirm("B13", now=T0)
        svc.assign("B13", chauffeur_ref="d", vehicle_ref="v",
                   start=PICKUP, end=PICKUP + timedelta(hours=1), now=T0)
        svc.milestone("B13", "onboard", PICKUP)
        svc.ledger.record(actor="ops", at=T0, booking_ref="B13",
                          category="fuel", amount_minor=100,
                          currency="NGN")
        e = next(iter(svc.ledger._entries.values()))
        svc.ledger.approve(e.entry_id, actor="fin", reason="x", at=T0)
        with pytest.raises(Exception, match="blend"):
            svc.complete("B13", at=PICKUP + timedelta(hours=1))


class TestScenario07TrackingLifecycle:
    """TRK-01/03/04: link active in window, dead after completion/expiry."""

    def test_window_and_revocation(self, svc):
        _book(svc, ref="B14")
        svc.confirm("B14", now=T0)
        svc.assign("B14", chauffeur_ref="d", vehicle_ref="v",
                   start=PICKUP, end=PICKUP + timedelta(hours=1), now=T0)
        raw, link = svc.issue_tracking_link(
            "B14", audience=Audience.PARTNER, purpose="partner visibility",
            now=T0)
        link.validate(raw, PICKUP + timedelta(minutes=5))    # works
        svc.cancel("B14", at=PICKUP + timedelta(minutes=10))
        with pytest.raises(LinkError):
            link.validate(raw, PICKUP + timedelta(minutes=15))


class TestScenario08ExistingBusinessNoCommission:
    """§6: phone booking from an existing customer → no commission."""

    def test_phone_existing_business(self, svc):
        _book(svc, ref="B15", channel="phone")
        res = svc.confirm("B15", now=T0)
        # phone is not a platform acquisition channel and no partner;
        # customer_first_seen unknown → UNKNOWN → not eligible
        assert not res.commission_eligible
        assert res.booking.commission_minor == 0


class TestScenario09StateMachineIntegrity:
    """BKG-01: illegal transitions are refused at the facade."""

    def test_assign_before_confirm_refused(self, svc):
        _book(svc, ref="B16")
        with pytest.raises(IntegrationError, match="QUOTED"):
            svc.assign("B16", chauffeur_ref="d", vehicle_ref="v",
                       start=PICKUP, end=PICKUP + timedelta(hours=1),
                       now=T0)

    def test_complete_before_start_refused(self, svc):
        _book(svc, ref="B17")
        svc.confirm("B17", now=T0)
        with pytest.raises(IntegrationError):
            svc.complete("B17", at=PICKUP + timedelta(hours=1))

    def test_cancel_terminal_refused(self, svc):
        _book(svc, ref="B18")
        svc.confirm("B18", now=T0)
        svc.cancel("B18", at=T0)
        with pytest.raises(IntegrationError):
            svc.cancel("B18", at=T0)
