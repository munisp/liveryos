"""LiveryOS <-> concierge-engine bridge — cross-platform onboarding seam.

The two platforms have complementary roles:
- concierge-engine (CE) is DEMAND: hotels, corporates, VIP clients ask an AI
  concierge; CE turns those asks into ServiceRequests.
- LiveryOS is SUPPLY: tenant fleets execute rides and settle money.

Onboarding therefore happens on BOTH sides, and this module is where they
meet:

1. CE onboards ONTO LiveryOS as a farm_in affiliate partner of each tenant
   (CE brings bookings in). It gets a partner record, a scoped API key,
   an SDK config and an event subscription — the same onboarding machinery
   every other integrator uses, nothing special-cased.
2. A transport owner who starts on CE (fleet supply) onboards ONTO LiveryOS
   via federation: CE-issued federation claims are validated (issuer
   allowlist, expiry, org identity — signature verification at the gateway,
   injectable here), and the fleet becomes a farm_out partner of CE's
   demand — or a full tenant when they want their own operation.
3. CE ServiceRequests are validated and mapped into the LiveryOS intake
   (Jev triage) with currency fencing intact.

Honesty rules (same platform discipline):
- A tenant that is not LIVE cannot accept partner onboarding — demand
  routed to a non-live tenant would silently black-hole.
- Federation claims are never trusted on structure alone; a verifier must
  be wired, else onboarding refuses (fail closed).
- Currency is never converted: a ServiceRequest in the wrong currency for
  the tenant's market is rejected, not converted.
"""

from .concierge_bridge import (
    BridgeError,
    CE_EVENT_TOPICS,
    DEMAND_PARTNER_SCOPES,
    SUPPLY_FLEET_SCOPES,
    ConciergeBridge,
    FederationClaims,
    PartnerOnboarding,
    ServiceRequestError,
    map_service_request,
    validate_federation_claims,
)
from .jwks import FederationError, JwksVerifier, rs256_verify
from .partner_http import make_partner_app
from .partner_flow import (
    Estimation,
    InMemoryBookingStore,
    InMemoryQuoteStore,
    PartnerFlow,
    PartnerFlowError,
)
from .partner_api import (
    PartnerApiError,
    build_quote_response,
    build_triage_response,
    validate_booking_request,
    validate_quote_request,
    validate_triage_request,
)
from .auth import (
    AuthError,
    InMemoryServiceKeyStore,
    ServiceKey,
    ServiceKeyStore,
    extract_key_from_header,
    require_scope,
)
from .ratelimit import (
    BridgeRateLimitError,
    Limiter,
    RateClass,
    RateLimitRefused,
    READ,
    WRITE,
    WEBHOOK,
    require_rate_limit,
)

__all__ = [
    "BridgeError", "CE_EVENT_TOPICS", "DEMAND_PARTNER_SCOPES",
    "SUPPLY_FLEET_SCOPES", "ConciergeBridge", "FederationClaims",
    "PartnerOnboarding", "ServiceRequestError", "map_service_request",
    "validate_federation_claims",
    "PartnerApiError", "build_quote_response", "build_triage_response",
    "validate_booking_request", "validate_quote_request",
    "validate_triage_request",
    "FederationError", "JwksVerifier", "rs256_verify",
    "Estimation", "InMemoryBookingStore", "InMemoryQuoteStore",
    "PartnerFlow", "PartnerFlowError", "make_partner_app",
    "AuthError", "InMemoryServiceKeyStore", "ServiceKey", "ServiceKeyStore",
    "extract_key_from_header", "require_scope",
    "BridgeRateLimitError", "Limiter", "RateClass", "RateLimitRefused",
    "READ", "WRITE", "WEBHOOK", "require_rate_limit",
]
