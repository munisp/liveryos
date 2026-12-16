"""Driver pay on completion + per-currency instant-payout limits (2026-12-16)."""

from livery_core.api.instant_payout_api import DEFAULT_PAYOUT_LIMITS, payout_limits
from livery_core.dispatch.doctype.livery_ride.livery_ride import (
    DEFAULT_DRIVER_SHARE_PCT, default_driver_earning)


def test_driver_earning_default_share_plus_tip():
    assert DEFAULT_DRIVER_SHARE_PCT == 70
    assert default_driver_earning(9500) == 6650          # EUR 95 fare -> EUR 66.50
    assert default_driver_earning(9500, tip_minor=1000) == 7650
    assert default_driver_earning(4_500_000, share_pct=80) == 3_600_000


def test_driver_earning_rejects_bad_share_and_negative_amounts():
    assert default_driver_earning(10000, share_pct=150) == 7000
    assert default_driver_earning(10000, share_pct=True) == 7000
    assert default_driver_earning(10000, share_pct="50") == 7000
    assert default_driver_earning(-500, tip_minor=-10) == 0
    assert default_driver_earning(0) == 0


def test_payout_limits_are_per_currency():
    ngn = payout_limits("ngn")
    assert ngn["per_amount_cap_minor"] == 10_000_000      # NGN 100,000, not NGN 200
    assert payout_limits("EUR") == DEFAULT_PAYOUT_LIMITS["EUR"]
    assert payout_limits("XXX") == {}                     # unknown currency: request()'s own defaults


def test_payout_limits_site_override_validated():
    conf = {"livery_instant_payout_limits": {"NGN": {
        "per_amount_cap_minor": 5_000_000, "per_day_cap_minor": -1, "fee_pct_bps": True,
        "unknown": 3}}}
    ngn = payout_limits("NGN", conf)
    assert ngn["per_amount_cap_minor"] == 5_000_000
    assert ngn["per_day_cap_minor"] == DEFAULT_PAYOUT_LIMITS["NGN"]["per_day_cap_minor"]
    assert "fee_pct_bps" not in ngn and "unknown" not in ngn


# ---- distance pricing (2026-12-16) ------------------------------------------------------------------
import pytest  # noqa: E402

from livery_core.bridge.partner_api import (PartnerApiError, road_km,  # noqa: E402
                                            validate_quote_request)

_BASE = {"pickup": "Humberto Delgado Airport, Lisbon", "dropoff": "Bairro Alto Hotel, Lisbon",
         "pickup_at": "2026-12-18T09:00:00Z", "passengers": 1, "service_type": "transfer",
         "currency": "EUR", "correlation_id": "sr_1:it_1"}


def _q(**extra):
    body = dict(_BASE, **extra)
    from livery_core.bridge.partner_api import CE_SERVICE_TYPES
    body["service_type"] = sorted(CE_SERVICE_TYPES)[0]
    return validate_quote_request(body, tenant_market="PT")


def test_points_optional_and_validated():
    assert _q()["pickup_point"] is None and _q()["dropoff_point"] is None
    q = _q(pickup_lat=38.7742, pickup_lng=-9.1342, dropoff_lat=38.7223, dropoff_lng=-9.1393)
    assert q["pickup_point"] == (38.7742, -9.1342)
    for bad in ({"pickup_lat": 38.7}, {"pickup_lat": 91, "pickup_lng": 0},
                {"pickup_lat": "38", "pickup_lng": -9}, {"pickup_lat": True, "pickup_lng": 1},
                {"dropoff_lat": float("nan"), "dropoff_lng": 1}):
        with pytest.raises(PartnerApiError):
            _q(**bad)


def test_road_km():
    km = road_km((38.7742, -9.1342), (38.7223, -9.1393))   # Lisbon airport -> city centre
    assert 7.0 < km < 8.0
    assert road_km(None, (1, 1)) == 0.0
