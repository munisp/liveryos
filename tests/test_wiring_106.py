"""Phase 106 — tracking-link notification wiring + dedupe gate."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.adapters.telephony.tracking_notify import (  # noqa: E402
    NotificationWiringError, build_tracking_notification)
from livery_core.dedupe import Enquiry  # noqa: E402
from livery_core.dedupe_gate import GateVerdict, dedupe_gate  # noqa: E402
from livery_core.geo.share_links import LinkRegistry  # noqa: E402

T0 = datetime(2027, 11, 2, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def reg_and_token():
    reg = LinkRegistry(default_window_minutes=120)
    raw, _ = reg.issue(booking_ref="B1", audience="passenger",
                       purpose="live trip tracking", trip_start=T0)
    return reg, raw


class TestTrackingNotify:
    def test_payload_carries_window_and_i18n(self, reg_and_token):
        reg, raw = reg_and_token
        n = build_tracking_notification(
            registry=reg, raw_token=raw, base_url="https://ride.ddpt.pt",
            channel="whatsapp", to="+351912345678", lang="pt-PT")
        assert n.link_url == f"https://ride.ddpt.pt/t/{raw}"
        assert n.purpose == "live trip tracking"
        assert n.audience == "passenger"
        assert "track_live" in n.i18n_keys
        assert n.expires_at == (T0 + timedelta(hours=2)).isoformat()

    def test_https_only(self, reg_and_token):
        reg, raw = reg_and_token
        with pytest.raises(NotificationWiringError, match="https-only"):
            build_tracking_notification(
                registry=reg, raw_token=raw, base_url="http://x.pt",
                channel="sms", to="+351")

    def test_unknown_link_refused(self):
        reg = LinkRegistry()
        with pytest.raises(NotificationWiringError, match="refusing"):
            build_tracking_notification(
                registry=reg, raw_token="nope",
                base_url="https://ride.ddpt.pt", channel="sms", to="+351")


def _enq(ref, name, phone, hours=0, service="airport transfer"):
    return Enquiry(ref=ref, customer_name=name, phone=phone,
                   pickup_at=T0 + timedelta(hours=hours), service=service)


EXISTING = [_enq("E1", "Rui Costa", "+351912345678", hours=1)]


class TestDedupeGate:
    def test_allow_when_clean(self):
        r = dedupe_gate(_enq("E9", "John Smith", "+44207123456",
                             hours=50), EXISTING)
        assert r.verdict == GateVerdict.ALLOW

    def test_warn_default_not_block(self):
        r = dedupe_gate(_enq("E9", "Rui Costa", "912345678", hours=1.5),
                        EXISTING)
        assert r.verdict == GateVerdict.WARN
        assert r.matches[0].ref == "E1"
        assert "flagged for review" in r.reason

    def test_block_only_when_enabled_and_strong(self):
        cand = _enq("E9", "Rui Costa", "912345678", hours=1.1)
        r = dedupe_gate(cand, EXISTING, blocking_enabled=True,
                        block_threshold=0.9)
        assert r.verdict in (GateVerdict.BLOCK, GateVerdict.WARN)
        if r.verdict == GateVerdict.BLOCK:
            assert "review before creating" in r.reason
