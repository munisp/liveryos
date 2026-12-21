"""Phase 99 — trip actuals (DSP-08) + delivery receipts (TRK-06)."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.dispatch.actuals import (  # noqa: E402
    Milestone, Position, compute_actuals, haversine_m)
from livery_core.adapters.telephony.receipts import (  # noqa: E402
    Delivery, DeliveryTracker, ReceiptError)

T0 = datetime(2027, 8, 10, 12, 0, tzinfo=timezone.utc)


def _track(start, legs):
    """legs: list of (minutes_offset, lat, lng)"""
    return [Position(lat, lng, start + timedelta(minutes=m))
            for m, lat, lng in legs]


class TestActuals:
    def test_happy_path_with_waiting(self):
        ms = [Milestone("accepted", T0),
              Milestone("en_route", T0 + timedelta(minutes=5)),
              Milestone("at_pickup", T0 + timedelta(minutes=25)),
              Milestone("onboard", T0 + timedelta(minutes=37)),
              Milestone("completed", T0 + timedelta(hours=1, minutes=10))]
        # dwell at pickup 25→37 min (12 min waiting), then drive
        track = _track(T0, [(0, 38.70, -9.14), (25, 38.7223, -9.1393),
                            (30, 38.7224, -9.1394), (37, 38.73, -9.15),
                            (50, 38.75, -9.20), (70, 38.74, -9.30)])
        rep = compute_actuals("B1", ms, track, gap_minutes=30)
        assert rep.started_at == T0 + timedelta(minutes=37)   # onboard
        assert rep.completed_at == T0 + timedelta(hours=1, minutes=10)
        assert rep.waiting_minutes == 12
        assert rep.distance_km > 5
        assert rep.exceptions == ()

    def test_missing_milestones_become_exceptions_not_zeros(self):
        rep = compute_actuals("B2", [], [])
        assert rep.started_at is None and rep.completed_at is None
        assert any("start milestone" in e for e in rep.exceptions)
        assert any("position data" in e for e in rep.exceptions)

    def test_position_gap_flagged_lower_bound(self):
        ms = [Milestone("en_route", T0),
              Milestone("completed", T0 + timedelta(hours=2))]
        track = _track(T0, [(0, 38.7, -9.1), (90, 38.8, -9.2),
                            (100, 38.9, -9.3)])
        rep = compute_actuals("B3", ms, track)
        assert any("lower bound" in e for e in rep.exceptions)

    def test_haversine_sane(self):
        d = haversine_m(38.7223, -9.1393, 38.7223, -9.1393)
        assert d == 0
        assert 8000 < haversine_m(38.7223, -9.1393, 38.8, -9.2) < 12000


class TestReceipts:
    def test_lifecycle(self):
        t = DeliveryTracker()
        t.register("m1", channel="whatsapp", booking_ref="B1", sent_at=T0)
        t.record_receipt("m1", "delivered", T0 + timedelta(minutes=1))
        rec = t.record_receipt("m1", "read", T0 + timedelta(minutes=2))
        assert rec.state == Delivery.READ
        assert [s for s, _ in rec.history] == [
            Delivery.SENT, Delivery.DELIVERED, Delivery.READ]

    def test_unknown_receipt_refused(self):
        t = DeliveryTracker()
        with pytest.raises(ReceiptError, match="refusing to fabricate"):
            t.record_receipt("ghost", "delivered", T0)

    def test_illegal_transitions(self):
        t = DeliveryTracker()
        t.register("m1", channel="sms", booking_ref="B1", sent_at=T0)
        with pytest.raises(ReceiptError):
            t.record_receipt("m1", "read", T0)      # must deliver first
        t.record_receipt("m1", "failed", T0)
        with pytest.raises(ReceiptError):
            t.record_receipt("m1", "delivered", T0)  # terminal

    def test_duplicate_register_refused(self):
        t = DeliveryTracker()
        t.register("m1", channel="sms", booking_ref="B1", sent_at=T0)
        with pytest.raises(ReceiptError):
            t.register("m1", channel="sms", booking_ref="B1", sent_at=T0)

    def test_follow_up_lists_stale_sent(self):
        t = DeliveryTracker()
        t.register("m1", channel="whatsapp", booking_ref="B1", sent_at=T0)
        t.register("m2", channel="sms", booking_ref="B2", sent_at=T0)
        t.record_receipt("m2", "delivered", T0 + timedelta(minutes=1))
        rep = t.report(now=T0 + timedelta(minutes=90))
        assert rep["counts"] == {"sent": 1, "delivered": 1,
                                 "read": 0, "failed": 0}
        assert [f["message_id"] for f in rep["follow_up"]] == ["m1"]
        assert "fallback" in rep["follow_up"][0]["indication"]
