"""Phase 98 — booking rules pack (DSP-03/BKG-06, BKG-08, PRT-05)."""
import sys
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.dispatch.conflicts import (  # noqa: E402
    AssignmentWindow, ConflictError, ConflictKind, Mode, ShiftWindow,
    check_schedule, detect_conflicts)
from livery_core.dispatch.cancellation import (  # noqa: E402
    CancellationError, CancellationPolicy, FeeType, Outcome, charge_for)
from livery_core.partner_policy import (  # noqa: E402
    PartnerPolicy, PolicyError, check_booking)

T0 = datetime(2027, 8, 3, 0, 0, tzinfo=timezone.utc)   # a Tuesday


def _w(ref, start_h, end_h, res="driver-1"):
    return AssignmentWindow(ref, res, T0 + timedelta(hours=start_h),
                            T0 + timedelta(hours=end_h))


class TestConflicts:
    def test_overlap_always_flagged(self):
        out = detect_conflicts(_w("B2", 11, 12), [_w("B1", 10, 11.5)])
        assert out[0].kind == ConflictKind.OVERLAP

    def test_inside_buffer_warn_vs_prevent(self):
        existing = [_w("B1", 9, 10)]
        cand = _w("B2", 10.25, 11)          # 15-min gap < 30 buffer
        warn = detect_conflicts(cand, existing, buffer_minutes=30)
        assert warn[0].kind == ConflictKind.INSIDE_BUFFER
        with pytest.raises(ConflictError):
            detect_conflicts(cand, existing, buffer_minutes=30,
                             mode=Mode.PREVENT)

    def test_outside_buffer_clean(self):
        assert detect_conflicts(_w("B2", 11, 12), [_w("B1", 9, 10)],
                                buffer_minutes=30) == []

    def test_different_resource_ignored(self):
        assert detect_conflicts(_w("B2", 10, 11), [_w("B1", 10, 11,
                                                       res="driver-2")]) == []

    def test_schedule_windows(self):
        shifts = [ShiftWindow(T0.weekday(), time(8), time(18))]
        assert check_schedule(_w("B1", 10, 12), shifts) == []
        out = check_schedule(_w("B1", 18.5, 20), shifts)
        assert out[0].kind == ConflictKind.OUTSIDE_SCHEDULE
        # no shifts = no constraint (documented)
        assert check_schedule(_w("B1", 23, 24), []) == []

    def test_overnight_shift(self):
        shifts = [ShiftWindow(T0.weekday(), time(20), time(6))]
        late = AssignmentWindow("B1", "d1", T0 + timedelta(hours=22),
                                T0 + timedelta(hours=23))  # 22:00–23:00
        assert check_schedule(late, shifts) == []


class TestCancellation:
    def _policy(self):
        return CancellationPolicy(
            name="DDPortugal standard", free_until_hours=24,
            late_fee_type=FeeType.PERCENT, late_fee_value=5000,
            no_show_fee_type=FeeType.PERCENT, no_show_fee_value=10000)

    def test_free_window(self):
        c = charge_for(self._policy(), price_minor=10000,
                       pickup_at=T0 + timedelta(hours=48),
                       cancelled_at=T0, outcome="cancelled")
        assert c.fee_minor == 0 and "free window" in c.reason

    def test_late_percent_fee(self):
        c = charge_for(self._policy(), price_minor=10000,
                       pickup_at=T0 + timedelta(hours=12),
                       cancelled_at=T0, outcome="cancelled")
        assert c.fee_minor == 5000 and "late fee" in c.reason

    def test_no_show_full_fee_capped_at_price(self):
        c = charge_for(self._policy(), price_minor=8000,
                       pickup_at=T0, cancelled_at=T0, outcome="no_show")
        assert c.fee_minor == 8000

    def test_flat_fee_never_exceeds_price(self):
        p = CancellationPolicy(name="flat", free_until_hours=24,
                               late_fee_type=FeeType.FLAT,
                               late_fee_value=99999)
        c = charge_for(p, price_minor=5000,
                       pickup_at=T0 + timedelta(hours=24),
                       cancelled_at=T0 + timedelta(hours=23),
                       outcome="cancelled")
        assert c.fee_minor == 5000

    def test_describe_is_visible_policy_text(self):
        text = self._policy().describe()
        assert "24h" in text and "50" in text

    def test_validation(self):
        with pytest.raises(CancellationError):
            CancellationPolicy(name="x", late_fee_type=FeeType.PERCENT,
                               late_fee_value=20000)


class TestPartnerPolicy:
    def test_blocks_and_flags(self):
        p = PartnerPolicy(partner_ref="HOTEL-1",
                          allowed_services=frozenset({"airport transfer"}),
                          booking_cutoff_minutes=120,
                          credit_limit_minor=100000)
        # disallowed service
        d = check_booking(p, service="yacht tour",
                          pickup_at=T0 + timedelta(hours=5), now=T0,
                          amount_minor=1000)
        assert not d.allowed and any("permitted services" in b
                                     for b in d.blockers)
        # inside cutoff
        d2 = check_booking(p, service="airport transfer",
                           pickup_at=T0 + timedelta(hours=1), now=T0,
                           amount_minor=1000)
        assert not d2.allowed and any("cut-off" in b for b in d2.blockers)
        # credit overage
        d3 = check_booking(p, service="airport transfer",
                           pickup_at=T0 + timedelta(hours=5), now=T0,
                           amount_minor=30000, outstanding_minor=80000)
        assert not d3.allowed and any("credit limit" in b
                                      for b in d3.blockers)
        # healthy booking, near-limit flag
        d4 = check_booking(p, service="airport transfer",
                           pickup_at=T0 + timedelta(hours=5), now=T0,
                           amount_minor=15000, outstanding_minor=70000)
        assert d4.allowed and any("80%" in f for f in d4.flags)

    def test_inactive_account_blocks(self):
        p = PartnerPolicy(partner_ref="H", account_active=False)
        assert not check_booking(p, service="x", pickup_at=T0, now=T0,
                                 amount_minor=1).allowed

    def test_validation(self):
        with pytest.raises(PolicyError):
            PartnerPolicy(partner_ref="H", credit_limit_minor=-1)
