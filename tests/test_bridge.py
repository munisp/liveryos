"""Bridge tests — dual-platform onboarding (LiveryOS supply <-> CE demand),
federation claims, ServiceRequest mapping, currency fencing."""
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.bridge import (  # noqa: E402
    BridgeError, ConciergeBridge, ServiceRequestError, map_service_request,
    validate_federation_claims,
)
from livery_core.onboarding import InMemoryApiKeyStore  # noqa: E402

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
EXP = int((NOW + timedelta(minutes=10)).timestamp())
ISSUERS = frozenset({"https://sso.concierge-engine.example/realms/ce"})


def claims(role="demand_partner", iss=list(ISSUERS)[0], exp=EXP, org="org-1"):
    return {"iss": iss, "role": role, "org_id": org,
            "org_name": "Concierge Engine", "exp": exp, "kid": "key-1"}


def make_bridge(status="live", verifier=None):
    return ConciergeBridge(
        api_keys=InMemoryApiKeyStore(),
        base_url="https://api.liveryos.example",
        allowed_issuers=ISSUERS,
        tenant_status=(lambda t: status) if status else None,
        claims_verifier=verifier or (lambda token: claims()))


# ---------------- federation claims ----------------

def test_claims_happy_path():
    fc = validate_federation_claims(claims(), allowed_issuers=ISSUERS,
                                    role="demand_partner", now=NOW)
    assert fc.org_id == "org-1" and fc.role == "demand_partner"


def test_claims_rejects_unknown_issuer():
    with pytest.raises(BridgeError, match="allowlist"):
        validate_federation_claims(claims(iss="https://evil.example"),
                                   allowed_issuers=ISSUERS,
                                   role="demand_partner", now=NOW)


def test_claims_rejects_wrong_role():
    with pytest.raises(BridgeError, match="role"):
        validate_federation_claims(claims(role="supply_fleet"),
                                   allowed_issuers=ISSUERS,
                                   role="demand_partner", now=NOW)


def test_claims_rejects_expired():
    with pytest.raises(BridgeError, match="expired"):
        validate_federation_claims(claims(exp=int((NOW - timedelta(seconds=1)).timestamp())),
                                   allowed_issuers=ISSUERS,
                                   role="demand_partner", now=NOW)


def test_claims_rejects_missing_org_and_kid():
    with pytest.raises(BridgeError, match="org_id"):
        validate_federation_claims(claims(org=""), allowed_issuers=ISSUERS,
                                   role="demand_partner", now=NOW)
    c = claims(); del c["kid"]
    with pytest.raises(BridgeError, match="key id"):
        validate_federation_claims(c, allowed_issuers=ISSUERS,
                                   role="demand_partner", now=NOW)


# ---------------- demand partner onboarding (CE -> LiveryOS) ----------------

def test_demand_partner_onboarding_happy_path():
    bridge = make_bridge()
    ob = bridge.onboard_demand_partner(
        tenant="acme", market="PT", ce_token="tok",
        ce_org_name="Concierge Engine", split_pct=Decimal("20"), now=NOW)
    assert ob.partner.partner_ref == "ce:org-1"
    assert ob.partner.direction == "farm_in"
    assert ob.partner.allows_farm_in() and not ob.partner.allows_farm_out()
    assert ob.partner.split_pct == Decimal("20")
    assert ob.sdk.currency == "EUR"
    assert "booking.created" in ob.event_topics
    # key is partner-scoped, not god-mode
    rec = bridge._keys.by_hash.__self__.for_tenant("acme")[0]
    assert "partner.farm_in" in rec.scopes
    assert "billing.manage" not in rec.scopes


def test_demand_onboarding_requires_live_tenant():
    bridge = make_bridge(status="running")
    with pytest.raises(BridgeError, match="not live"):
        bridge.onboard_demand_partner(
            tenant="acme", market="PT", ce_token="tok",
            ce_org_name="CE", split_pct=Decimal("20"), now=NOW)


def test_onboarding_fails_closed_without_status_lookup():
    bridge = make_bridge(status=None)
    with pytest.raises(BridgeError, match="status lookup"):
        bridge.onboard_demand_partner(
            tenant="acme", market="PT", ce_token="tok",
            ce_org_name="CE", split_pct=Decimal("20"), now=NOW)


def test_onboarding_fails_closed_without_verifier():
    bridge = ConciergeBridge(
        api_keys=InMemoryApiKeyStore(),
        base_url="https://api.liveryos.example",
        allowed_issuers=ISSUERS,
        tenant_status=lambda t: "live", claims_verifier=None)
    with pytest.raises(BridgeError, match="verifier"):
        bridge.onboard_demand_partner(
            tenant="acme", market="PT", ce_token="tok",
            ce_org_name="CE", split_pct=Decimal("20"), now=NOW)


def test_demand_split_bounds():
    bridge = make_bridge()
    with pytest.raises(BridgeError, match="split_pct"):
        bridge.onboard_demand_partner(
            tenant="acme", market="PT", ce_token="tok",
            ce_org_name="CE", split_pct=Decimal("100"), now=NOW)


# ---------------- supply fleet onboarding (CE fleet -> LiveryOS) ----------------

def test_supply_fleet_onboarding_quote_per_booking():
    bridge = make_bridge(
        verifier=lambda token: claims(role="supply_fleet", org="fleet-9"))
    ob = bridge.onboard_supply_fleet(tenant="acme", market="PT",
                                     ce_token="tok", now=NOW)
    assert ob.partner.partner_ref == "cefleet:fleet-9"
    assert ob.partner.direction == "farm_out"
    assert ob.partner.split_pct is None        # quote per booking, not blind split
    assert "trips.accept" in bridge._keys.for_tenant("acme")[0].scopes


# ---------------- ServiceRequest mapping ----------------

def good_sr():
    return {"request_id": "sr-1", "service_type": "transport",
            "pickup": "Hotel Avenida", "dropoff": "LIS Airport",
            "pickup_at": "2026-12-12T06:00:00Z", "service_class": "executive",
            "currency": "EUR", "channel": "whatsapp", "vip": True}


def test_service_request_maps_cleanly():
    m = map_service_request(good_sr(), tenant_market="PT")
    assert m["request_id"] == "sr-1"
    assert m["currency"] == "EUR"
    assert m["extra_state"]["channel"] == "concierge_engine"
    assert m["vip"] is True


def test_service_request_currency_fence():
    sr = good_sr(); sr["currency"] = "USD"
    with pytest.raises(ServiceRequestError, match="never auto-converts"):
        map_service_request(sr, tenant_market="PT")


def test_service_request_rejects_non_transport():
    sr = good_sr(); sr["service_type"] = "yacht"
    with pytest.raises(ServiceRequestError, match="transport work"):
        map_service_request(sr, tenant_market="PT")


def test_service_request_missing_fields():
    with pytest.raises(ServiceRequestError, match="pickup_at"):
        map_service_request({k: v for k, v in good_sr().items()
                             if k != "pickup_at"}, tenant_market="PT")


def test_service_request_notes_truncated():
    sr = good_sr(); sr["notes"] = "x" * 1000
    assert len(map_service_request(sr, tenant_market="PT")["notes"]) == 500
