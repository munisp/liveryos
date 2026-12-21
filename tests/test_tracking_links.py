"""Phase 94 — secure tracking links (DDPortugal BRD §5.6, TRK-01/03/04)."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.geo.share_links import (  # noqa: E402
    Audience, LinkError, LinkRegistry, render_position)

T0 = datetime(2027, 5, 1, 9, 0, tzinfo=timezone.utc)
POS = {"lat": 38.7223, "lng": -9.1393, "updated_at": "2027-05-01T09:10Z",
       "status": "en_route", "driver_name": "Rui Costa",
       "driver_phone": "+351900000000", "internal_ref": "DRV-44"}


@pytest.fixture
def reg():
    return LinkRegistry(default_window_minutes=120)


class TestIssuance:
    def test_window_and_defaults(self, reg):
        raw, link = reg.issue(booking_ref="B1", audience="passenger",
                              purpose="live trip tracking",
                              trip_start=T0, now=T0)
        assert link.not_before == T0
        assert link.expires_at == T0 + timedelta(hours=2)
        assert raw and link.token_hash != raw           # hash only

    def test_purpose_required(self, reg):
        with pytest.raises(LinkError):
            reg.issue(booking_ref="B1", audience="passenger", purpose="",
                      trip_start=T0)

    def test_trip_end_extends_window(self, reg):
        _, link = reg.issue(booking_ref="B1", audience="partner",
                            purpose="partner visibility", trip_start=T0,
                            trip_end=T0 + timedelta(hours=1))
        assert link.expires_at == T0 + timedelta(hours=3)


class TestValidation:
    def test_happy_path_and_audit(self, reg):
        raw, _ = reg.issue(booking_ref="B1", audience="passenger",
                           purpose="live trip tracking", trip_start=T0)
        out = render_position(reg.get(raw), raw, POS,
                              at=T0 + timedelta(minutes=10))
        assert out["lat"] == POS["lat"]
        link = reg.get(raw)
        assert link.accesses[-1].allowed

    def test_wrong_token_denied_and_logged(self, reg):
        raw, link = reg.issue(booking_ref="B1", audience="passenger",
                              purpose="p", trip_start=T0)
        with pytest.raises(LinkError):
            link.validate("wrong", T0 + timedelta(minutes=1))
        assert link.accesses[-1].reason == "unknown token"

    def test_expiry_blocks_access(self, reg):           # TRK-04
        raw, link = reg.issue(booking_ref="B1", audience="passenger",
                              purpose="p", trip_start=T0)
        with pytest.raises(LinkError, match="expired"):
            link.validate(raw, T0 + timedelta(hours=2, minutes=1))

    def test_not_before_blocks_early_access(self, reg):
        raw, link = reg.issue(booking_ref="B1", audience="passenger",
                              purpose="p", trip_start=T0)
        with pytest.raises(LinkError, match="not active"):
            link.validate(raw, T0 - timedelta(minutes=1))

    def test_trip_completion_revokes_all_links(self, reg):  # TRK-04
        raw1, _ = reg.issue(booking_ref="B1", audience="passenger",
                            purpose="p", trip_start=T0)
        raw2, _ = reg.issue(booking_ref="B1", audience="partner",
                            purpose="p", trip_start=T0)
        other, _ = reg.issue(booking_ref="B2", audience="passenger",
                             purpose="p", trip_start=T0)
        n = reg.on_trip_completed("B1", at=T0 + timedelta(hours=1))
        assert n == 2
        with pytest.raises(LinkError, match="no longer active"):
            reg.get(raw1).validate(raw1, T0 + timedelta(hours=1, minutes=1))
        # unrelated booking link unaffected
        reg.get(other).validate(other, T0 + timedelta(hours=1, minutes=1))

    def test_revoke_is_idempotent(self, reg):
        raw, _ = reg.issue(booking_ref="B1", audience="passenger",
                           purpose="p", trip_start=T0)
        reg.revoke(raw, at=T0, reason="ops cancel")
        link = reg.revoke(raw, at=T0, reason="duplicate call")
        assert link.revoke_reason == "ops cancel"


class TestAudienceScoping:
    def test_passenger_sees_driver_first_name_only(self, reg):
        raw, link = reg.issue(booking_ref="B1", audience=Audience.PASSENGER,
                              purpose="p", trip_start=T0)
        out = render_position(link, raw, POS, at=T0 + timedelta(minutes=5))
        assert out["driver_first_name"] == "Rui"
        assert "driver_phone" not in out and "internal_ref" not in out

    def test_partner_gets_no_driver_identity(self, reg):
        raw, link = reg.issue(booking_ref="B1", audience=Audience.PARTNER,
                              purpose="p", trip_start=T0)
        out = render_position(link, raw, POS, at=T0 + timedelta(minutes=5))
        assert "driver_first_name" not in out
        assert "driver_phone" not in out and "internal_ref" not in out
        assert out["lat"] == POS["lat"]
