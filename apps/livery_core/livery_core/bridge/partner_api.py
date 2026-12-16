"""Partner-facing API intake — the LiveryOS half of the CE wire contract.

concierge-engine's partnerbridge (Go) POSTs to:
- /api/partner/quotes     QuoteRequest  -> Quote response
- /api/partner/bookings   BookingRequest + Idempotency-Key header
- /api/partner/jev/triage TriageRequest -> TriageResponse

This module validates those payloads and builds the responses, mirroring
the Go-side rules EXACTLY — both sides enforce, neither trusts the other.
The shared fixtures under contracts/ce-liveryos/ pin the byte-level
contract in both repos' CI.

Honesty rules (same platform discipline):
- Currency is fenced per market and never converted.
- Non-positive amounts never leave the building (an unbookable quote is
  an error, not a quote).
- Fallback triage responses carry confidence=null — provenance is never
  dressed up as model confidence.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from ..rate_engine.engine import Quote
from .concierge_bridge import CE_SERVICE_TYPES, MARKET_CURRENCY, BridgeError

QUOTE_TTL_SECONDS = 900
PARTNER_CHANNELS = ("whatsapp", "voice", "portal", "widget")
MAX_METADATA_ENTRIES = 16
MAX_METADATA_VALUE = 200
MAX_NOTES = 500


class PartnerApiError(BridgeError):
    pass


def _require_str(body: dict, field: str) -> str:
    value = body.get(field)
    if not isinstance(value, str) or not value.strip():
        raise PartnerApiError(f"quote request missing {field!r}")
    return value.strip()


def parse_rfc3339(value: str) -> datetime:
    """RFC3339, tz-aware only — a naive pickup time is an ambiguity the
    dispatch pipeline must never see (CE's client documents the same rule)."""
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        raise PartnerApiError(f"pickup_at {value!r} is not RFC3339")
    if dt.tzinfo is None:
        raise PartnerApiError("pickup_at must be timezone-aware")
    return dt


def validate_quote_request(body: dict, *, tenant_market: str) -> dict:
    """CE QuoteRequest -> normalized intake. Mirrors client.go's
    validateQuoteRequest rule-for-rule."""
    if tenant_market not in MARKET_CURRENCY:
        raise PartnerApiError(f"unknown tenant market {tenant_market!r}")
    if not isinstance(body, dict):
        raise PartnerApiError("quote request must be a JSON object")
    pickup = _require_str(body, "pickup")
    dropoff = _require_str(body, "dropoff")
    pickup_at_raw = _require_str(body, "pickup_at")
    pickup_at = parse_rfc3339(pickup_at_raw)
    passengers = body.get("passengers")
    if isinstance(passengers, bool) or not isinstance(passengers, int) \
            or passengers <= 0:
        raise PartnerApiError("passengers must be a positive integer")
    service_type = _require_str(body, "service_type")
    if service_type not in CE_SERVICE_TYPES:
        raise PartnerApiError(
            f"service_type {service_type!r} not farmable — CE farm-in is "
            f"{sorted(CE_SERVICE_TYPES)} only")
    currency = _require_str(body, "currency").upper()
    if currency != MARKET_CURRENCY[tenant_market]:
        raise PartnerApiError(
            f"currency {currency} fenced — market {tenant_market} settles "
            f"in {MARKET_CURRENCY[tenant_market]}; LiveryOS never converts")
    correlation_id = _require_str(body, "correlation_id")
    return {
        "pickup": pickup,
        "dropoff": dropoff,
        "pickup_at": pickup_at,
        "passengers": passengers,
        "service_type": service_type,
        "currency": currency,
        "correlation_id": correlation_id,
        # Optional (2026-12-16): the trip's end points when CE knows them, for distance pricing.
        "pickup_point": _optional_point(body, "pickup"),
        "dropoff_point": _optional_point(body, "dropoff"),
    }


def _optional_point(body: dict, prefix: str):
    """(lat, lng) from body[prefix_lat]/[prefix_lng], None when both are absent. Half a point, a
    non-number or an out-of-range value is refused, never guessed."""
    lat, lng = body.get(f"{prefix}_lat"), body.get(f"{prefix}_lng")
    if lat is None and lng is None:
        return None
    for name, v, lim in ((f"{prefix}_lat", lat, 90), (f"{prefix}_lng", lng, 180)):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or not -lim <= v <= lim:
            raise PartnerApiError(f"{name} must be a number between -{lim} and {lim}")
    return (float(lat), float(lng))


def road_km(a, b) -> float:
    """Driving distance estimate between two (lat, lng) points: great-circle distance x 1.3 (city roads
    are not straight). 0 when either point is unknown."""
    if not a or not b:
        return 0.0
    from math import asin, cos, radians, sin, sqrt
    la1, lo1, la2, lo2 = map(radians, (a[0], a[1], b[0], b[1]))
    h = sin((la2 - la1) / 2) ** 2 + cos(la1) * cos(la2) * sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371.0 * asin(sqrt(h)) * 1.3


def build_quote_response(quote: Quote, *, quote_id: str, currency: str,
                         expires_at: datetime,
                         engine: str = "rate_engine") -> dict:
    """Rate-engine Quote -> CE's expected Quote JSON. A non-positive
    amount is refused: CE books against this number, so handing it a zero
    would be silently farming unpriced demand."""
    if not quote_id:
        raise PartnerApiError("quote response requires a quote id")
    if quote.final_minor <= 0:
        raise PartnerApiError(
            f"refusing to emit non-positive quote amount {quote.final_minor}")
    if quote.ctx.currency != currency:
        raise PartnerApiError(
            f"quote currency {quote.ctx.currency} != response currency "
            f"{currency} — drift refused")
    if expires_at.tzinfo is None:
        raise PartnerApiError("expires_at must be timezone-aware")
    return {
        "quote_id": quote_id,
        "amount_minor": quote.final_minor,
        "currency": currency,
        "expires_at": expires_at.astimezone(timezone.utc)
        .isoformat().replace("+00:00", "Z"),
        "engine": engine,
    }


def validate_booking_request(body: dict, *,
                             idempotency_key: Optional[str]) -> dict:
    """CE BookingRequest. The idempotency key travels in the
    Idempotency-Key HEADER (never the body) — same rule as the Go client."""
    if not isinstance(body, dict):
        raise PartnerApiError("booking request must be a JSON object")
    quote_id = body.get("quote_id")
    if not isinstance(quote_id, str) or not quote_id.strip():
        raise PartnerApiError("booking requires a quote — unpriced demand "
                              "is never farmed")
    correlation_id = body.get("correlation_id")
    if not isinstance(correlation_id, str) or not correlation_id.strip():
        raise PartnerApiError("booking requires correlation_id")
    if not idempotency_key or not idempotency_key.strip():
        raise PartnerApiError("idempotency key required for any booking "
                              "(Idempotency-Key header)")
    notes = body.get("notes", "")
    if not isinstance(notes, str):
        raise PartnerApiError("notes must be a string")
    return {
        "quote_id": quote_id.strip(),
        "correlation_id": correlation_id.strip(),
        "idempotency_key": idempotency_key.strip(),
        "notes": notes.strip()[:MAX_NOTES],
    }


def validate_triage_request(body: dict) -> dict:
    """CE TriageRequest -> normalized intake for Jev. message_ref must
    already be a sha256 hex digest — the PII fence is contractual: the
    message itself never crosses the seam."""
    if not isinstance(body, dict):
        raise PartnerApiError("triage request must be a JSON object")
    tenant = body.get("tenant")
    if not isinstance(tenant, str) or not tenant.strip():
        raise PartnerApiError("triage request missing tenant")
    channel = body.get("channel")
    if channel not in PARTNER_CHANNELS:
        raise PartnerApiError(
            f"channel {channel!r} not in {sorted(PARTNER_CHANNELS)}")
    ref = body.get("message_ref")
    # CE's RedactMessage emits "sha256:<64 lowercase hex>" — that exact
    # shape is the contract (pinned by contracts/ce-liveryos fixtures).
    if not isinstance(ref, str) or not ref.startswith("sha256:") or \
            len(ref) != 71 or \
            any(c not in "0123456789abcdef" for c in ref[7:]):
        raise PartnerApiError(
            "message_ref must be 'sha256:' + lowercase hex digest — the "
            "message itself never crosses the seam")
    metadata = body.get("metadata", {})
    if not isinstance(metadata, dict) or \
            len(metadata) > MAX_METADATA_ENTRIES or \
            any(not isinstance(k, str) or not isinstance(v, str) or
                len(v) > MAX_METADATA_VALUE for k, v in metadata.items()):
        raise PartnerApiError(
            "metadata must be a small string map (pseudonymized only)")
    return {
        "tenant": tenant.strip(),
        "channel": channel,
        "message_ref": ref,
        "metadata": dict(metadata),
    }


def build_triage_response(*, intent: str, complexity: int, action: str,
                          engine: str,
                          confidence: Optional[float] = None) -> dict:
    """TriageResult -> CE's TriageResponse JSON. Fallback provenance is
    serialized as confidence=null — CE's TriageHook reads nil confidence
    as fallback and NEVER auto-quotes on it."""
    if action not in ("auto_quote", "llm_assist", "human"):
        raise PartnerApiError(f"unknown triage action {action!r}")
    if engine not in ("jev", "fallback-rules"):
        raise PartnerApiError(f"unknown triage engine {engine!r}")
    if confidence is not None and not (0.0 <= confidence <= 1.0):
        raise PartnerApiError("confidence out of range")
    if engine == "fallback-rules" and confidence is not None:
        raise PartnerApiError(
            "fallback provenance must not carry a confidence score")
    return {
        "intent": intent,
        "confidence": confidence,
        "complexity": complexity,
        "action": action,
        "engine": engine,
    }
