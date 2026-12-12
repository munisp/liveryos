"""Cross-platform onboarding: concierge-engine (demand) <-> LiveryOS (supply)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Callable, Optional

from ..affiliates.engine import Partner
from ..onboarding.apikeys import ApiKeyStore, SDKConfig, issue_key, sdk_config


class BridgeError(RuntimeError):
    pass


class ServiceRequestError(BridgeError):
    pass


# CE needs to see what happens to the bookings it farms in — plus the
# Phase BF reverse seam: incidents become CE cases, fleet applications
# become CE partner leads.
CE_EVENT_TOPICS = (
    "booking.created",
    "trip.assigned",
    "trip.status_changed",
    "invoice.paid",
    "incident.reported",
    "partnerlead.submitted",
)

# Least-privilege scopes for each onboarding direction.
DEMAND_PARTNER_SCOPES = frozenset({
    "partner.farm_in", "bookings.create", "quotes.request", "events.subscribe"})
SUPPLY_FLEET_SCOPES = frozenset({
    "partner.farm_out", "trips.accept", "trips.status", "position.report"})

CE_SERVICE_TYPES = ("transport", "multi_service")   # what CE may farm in
MARKET_CURRENCY = {"PT": "EUR", "NG": "NGN"}

TenantStatusLookup = Callable[[str], str]   # tenant -> workflow status
ClaimsVerifier = Callable[[str], dict]      # token -> verified claims


@dataclass(frozen=True)
class FederationClaims:
    issuer: str
    org_id: str
    org_name: str
    role: str                       # "demand_partner" | "supply_fleet"
    expires_at: datetime
    key_id: str


@dataclass(frozen=True)
class PartnerOnboarding:
    tenant: str
    partner: Partner
    api_key_id: str
    sdk: SDKConfig
    event_topics: tuple
    direction: str


def validate_federation_claims(claims: dict, *, allowed_issuers: frozenset,
                               role: str,
                               now: Optional[datetime] = None) -> FederationClaims:
    """Structural validation of CE federation claims. Signature verification
    belongs at the gateway (JWKS); by the time claims reach here they must
    already be verified — structure is what we enforce: right issuer, right
    role, unexpired, identified org, identified key."""
    now = now or datetime.now(timezone.utc)
    iss = str(claims.get("iss", ""))
    if iss not in allowed_issuers:
        raise BridgeError(f"issuer {iss!r} not in federation allowlist")
    if str(claims.get("role", "")) != role:
        raise BridgeError(f"claims role must be {role!r}")
    org = str(claims.get("org_id", ""))
    if not org:
        raise BridgeError("claims missing org_id — anonymous federation is "
                          "not federation")
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or datetime.fromtimestamp(
            exp, tz=timezone.utc) <= now:
        raise BridgeError("federation claims expired")
    kid = str(claims.get("kid", ""))
    if not kid:
        raise BridgeError("claims missing key id — untraceable signing key")
    return FederationClaims(
        issuer=iss, org_id=org, org_name=str(claims.get("org_name", org)),
        role=role,
        expires_at=datetime.fromtimestamp(exp, tz=timezone.utc), key_id=kid)


def map_service_request(sr: dict, *, tenant_market: str) -> dict:
    """Validate a CE ServiceRequest and map it to LiveryOS intake state +
    booking draft. Wrong currency for the tenant's market is REJECTED —
    never converted."""
    if tenant_market not in MARKET_CURRENCY:
        raise ServiceRequestError(f"unknown tenant market {tenant_market!r}")
    if not isinstance(sr, dict):
        raise ServiceRequestError("service request must be a dict")
    for f in ("request_id", "service_type", "pickup", "dropoff",
              "pickup_at", "service_class", "currency"):
        if not sr.get(f):
            raise ServiceRequestError(f"service request missing {f!r}")
    if sr["service_type"] not in CE_SERVICE_TYPES:
        raise ServiceRequestError(
            f"service_type {sr['service_type']!r} is not transport work — "
            f"CE farms in {sorted(CE_SERVICE_TYPES)} only")
    currency = str(sr["currency"]).upper()
    if currency != MARKET_CURRENCY[tenant_market]:
        raise ServiceRequestError(
            f"currency {currency} does not match tenant market "
            f"{tenant_market} ({MARKET_CURRENCY[tenant_market]}) — LiveryOS "
            "never auto-converts")
    return {
        "request_id": str(sr["request_id"]),
        "service_type": sr["service_type"],
        "pickup": str(sr["pickup"]),
        "dropoff": str(sr["dropoff"]),
        "pickup_at": str(sr["pickup_at"]),
        "service_class": str(sr["service_class"]),
        "currency": currency,
        "channel": str(sr.get("channel", "concierge_engine")),
        "vip": bool(sr.get("vip", False)),
        "notes": str(sr.get("notes", ""))[:500],
        "extra_state": {
            "request_id": str(sr["request_id"]),
            "channel": "concierge_engine",
            "service_type": sr["service_type"],
            "vip": bool(sr.get("vip", False)),
        },
    }


class ConciergeBridge:
    """Onboards both directions of the CE <-> LiveryOS seam."""

    def __init__(self, *, api_keys: ApiKeyStore, base_url: str,
                 allowed_issuers: frozenset,
                 tenant_status: Optional[TenantStatusLookup] = None,
                 claims_verifier: Optional[ClaimsVerifier] = None):
        self._keys = api_keys
        self._base_url = base_url
        self._issuers = frozenset(allowed_issuers)
        self._tenant_status = tenant_status
        self._verifier = claims_verifier

    def _require_live(self, tenant: str) -> None:
        if self._tenant_status is None:
            raise BridgeError("no tenant-status lookup wired — refusing to "
                              "onboard onto an unverified tenant")
        status = self._tenant_status(tenant)
        if status != "live":
            raise BridgeError(
                f"tenant {tenant!r} is {status!r}, not live — demand routed "
                "to a non-live tenant would silently black-hole")

    def _require_verifier(self) -> ClaimsVerifier:
        if self._verifier is None:
            raise BridgeError("no claims verifier wired — federation fails "
                              "closed, never open")
        return self._verifier

    def onboard_demand_partner(self, *, tenant: str, market: str,
                               ce_token: str, ce_org_name: str,
                               split_pct: Decimal,
                               now: Optional[datetime] = None) -> PartnerOnboarding:
        """CE onboards onto a LIVE LiveryOS tenant as a farm_in partner."""
        self._require_live(tenant)
        claims = validate_federation_claims(
            self._require_verifier()(ce_token),
            allowed_issuers=self._issuers, role="demand_partner", now=now)
        if not (Decimal("0") < split_pct < Decimal("100")):
            raise BridgeError(f"split_pct {split_pct} out of range")
        partner = Partner(partner_ref=f"ce:{claims.org_id}",
                          direction="farm_in", split_pct=split_pct)
        plaintext, rec = issue_key(
            self._keys, tenant=tenant, label=f"ce-demand-{claims.org_id}",
            scopes=DEMAND_PARTNER_SCOPES, now=now)
        sdk = sdk_config(tenant=tenant, market=market,
                         base_url=self._base_url,
                         scopes=DEMAND_PARTNER_SCOPES)
        return PartnerOnboarding(
            tenant=tenant, partner=partner, api_key_id=rec.key_id, sdk=sdk,
            event_topics=CE_EVENT_TOPICS, direction="farm_in")

    def onboard_supply_fleet(self, *, tenant: str, market: str,
                             ce_token: str,
                             now: Optional[datetime] = None) -> PartnerOnboarding:
        """A CE-side fleet onboards onto LiveryOS as a farm_out partner —
        CE's demand can be routed to this fleet (overflow/VIP work)."""
        self._require_live(tenant)
        claims = validate_federation_claims(
            self._require_verifier()(ce_token),
            allowed_issuers=self._issuers, role="supply_fleet", now=now)
        partner = Partner(partner_ref=f"cefleet:{claims.org_id}",
                          direction="farm_out", split_pct=None)  # quote per booking
        plaintext, rec = issue_key(
            self._keys, tenant=tenant, label=f"ce-supply-{claims.org_id}",
            scopes=SUPPLY_FLEET_SCOPES, now=now)
        sdk = sdk_config(tenant=tenant, market=market,
                         base_url=self._base_url,
                         scopes=SUPPLY_FLEET_SCOPES)
        return PartnerOnboarding(
            tenant=tenant, partner=partner, api_key_id=rec.key_id, sdk=sdk,
            event_topics=("trip.assigned", "trip.status_changed"),
            direction="farm_out")
