"""Partner booking lifecycle — the FUNCTIONAL seam between CE and LiveryOS.

partner_api.py validates the wire; this module runs the flow behind it:

    CE quote request  -> priced quote (rate engine, currency-fenced)
    CE booking        -> idempotent booking + booking.created outbox event
    dispatch assigns  -> trip.assigned outbox event
    invoice settles   -> invoice.paid outbox event

Every event is one the CE Receiver (contract-verified in Phase Y) accepts:
topics come from CE_EVENT_TOPICS, bodies are signed by the outbox's normal
webhook_deliver path, delivery is at-least-once and CE dedupes on event_id.

Rules that make this honest:
- Quote and booking ids are DETERMINISTIC (uuid5 over tenant + correlation
  id / quote id): a CE retry re-finds the same object instead of creating
  duplicates — idempotency by construction, belt-and-braces with the
  IdempotencyGuard on the booking command.
- The invoice amount comes from the STORED booking. The caller never
  supplies an amount — a partner cannot type its own invoice.
- A quote expires (QUOTE_TTL_SECONDS) and a booking against an expired,
  unknown, cross-tenant, or currency-drifted quote is refused.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional, Protocol

from ..adapters.outbox import OutboxRow
from ..funds.idempotency import IdempotencyGuard
from ..rate_engine.engine import QuoteContext, RateRule, price
from .concierge_bridge import CE_EVENT_TOPICS, MARKET_CURRENCY, BridgeError
from .partner_api import (QUOTE_TTL_SECONDS, build_quote_response,
                          validate_booking_request, validate_quote_request)

_NS = uuid.uuid5(uuid.NAMESPACE_URL, "https://liveryos.example/partner-flow")

BOOKING_CREATED = "booking.created"
TRIP_ASSIGNED = "trip.assigned"
INVOICE_PAID = "invoice.paid"

assert {BOOKING_CREATED, TRIP_ASSIGNED, INVOICE_PAID} <= set(CE_EVENT_TOPICS)


class PartnerFlowError(BridgeError):
    pass


@dataclass(frozen=True)
class Estimation:
    """Distance/time estimate inputs for the rate engine (Valhalla in
    production; injected so tests are deterministic)."""
    base_minor: int
    pickup_lat: float = 0.0
    pickup_lng: float = 0.0


Estimator = Callable[[str, str], Estimation]   # (pickup, dropoff)


@dataclass(frozen=True)
class StoredQuote:
    quote_id: str
    tenant: str
    intake: dict
    amount_minor: int
    currency: str
    expires_at: datetime
    engine: str


@dataclass(frozen=True)
class StoredBooking:
    booking_id: str
    tenant: str
    quote_id: str
    correlation_id: str
    amount_minor: int
    currency: str
    status: str                 # created -> assigned -> paid
    created_at: datetime
    driver_id: Optional[str] = None
    vehicle_plate: Optional[str] = None
    invoice_id: Optional[str] = None


class QuoteStore(Protocol):
    def get(self, quote_id: str) -> Optional[StoredQuote]: ...
    def put(self, quote: StoredQuote) -> None: ...


class BookingStore(Protocol):
    def get(self, booking_id: str) -> Optional[StoredBooking]: ...
    def put(self, booking: StoredBooking) -> None: ...


class InMemoryQuoteStore:
    def __init__(self):
        self._data: dict[str, StoredQuote] = {}

    def get(self, quote_id):
        return self._data.get(quote_id)

    def put(self, quote):
        self._data[quote.quote_id] = quote


class InMemoryBookingStore:
    def __init__(self):
        self._data: dict[str, StoredBooking] = {}

    def get(self, booking_id):
        return self._data.get(booking_id)

    def put(self, booking):
        self._data[booking.booking_id] = booking


def _utc(now: Optional[datetime]) -> datetime:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise PartnerFlowError("internal clock must be timezone-aware")
    return now


class PartnerFlow:
    """Runs the CE farm-in lifecycle against a tenant."""

    def __init__(self, *, estimator: Estimator, guard: IdempotencyGuard,
                 promo_store=None,
                 quote_store: QuoteStore, booking_store: BookingStore,
                 outbox_sink: Callable[[OutboxRow], None]):
        self._estimator = estimator
        self._guard = guard
        self._promos = promo_store          # None = promo codes refused
        self._quotes = quote_store
        self._bookings = booking_store
        self._outbox = outbox_sink

    def _emit(self, *, topic: str, tenant: str, key: str, payload: dict,
              now: datetime) -> None:
        if topic not in CE_EVENT_TOPICS:
            raise PartnerFlowError(f"topic {topic!r} not in CE subscription")
        self._outbox(OutboxRow(
            event_id="evt_" + uuid.uuid5(_NS, f"{topic}:{key}").hex[:24],
            type=topic, tenant=tenant, payload=payload, occurred_at=now))

    def request_quote(self, body: dict, *, tenant: str, market: str,
                      rules: list[RateRule],
                      now: Optional[datetime] = None) -> dict:
        """Validate + price a CE quote request. Retries return the same
        quote while it lives (deterministic id)."""
        now = _utc(now)
        intake = validate_quote_request(body, tenant_market=market)
        quote_id = "q_" + uuid.uuid5(
            _NS, f"quote:{tenant}:{intake['correlation_id']}").hex[:24]
        existing = self._quotes.get(quote_id)
        if existing is not None and existing.expires_at > now:
            return build_quote_response(
                quote=_FakeQuote(existing.amount_minor, existing.currency),
                quote_id=quote_id, currency=existing.currency,
                expires_at=existing.expires_at, engine=existing.engine)
        est = self._estimator(intake["pickup"], intake["dropoff"])
        if est.base_minor <= 0:
            raise PartnerFlowError(
                f"estimator returned non-positive base {est.base_minor} — "
                "refusing to price")
        lead = max(0, int((intake["pickup_at"] - now).total_seconds() // 60))
        ctx = QuoteContext(
            tenant=tenant, currency=intake["currency"],
            service_class="standard", base_minor=est.base_minor,
            pickup_at=intake["pickup_at"], pickup_lat=est.pickup_lat,
            pickup_lng=est.pickup_lng, lead_minutes=lead)
        quote = price(ctx, rules)
        # Phase AN-1: optional promo code — validated (expiry, caps,
        # currency fence) and traced like any other rule application.
        promo_code = (body.get("promo_code") or "").strip()
        if promo_code:
            if self._promos is None:
                raise PartnerFlowError(
                    "promo codes are not enabled for this tenant — "
                    "refused, not silently ignored")
            from ..rate_engine.promos import apply_promo, validate_promo
            promo = validate_promo(
                self._promos, tenant=tenant, code=promo_code,
                customer=intake["correlation_id"],
                currency=intake["currency"],
                service_class=ctx.service_class, now=now)
            quote = apply_promo(quote, promo)
        expires_at = now + timedelta(seconds=QUOTE_TTL_SECONDS)
        response = build_quote_response(
            quote, quote_id=quote_id, currency=intake["currency"],
            expires_at=expires_at)
        self._quotes.put(StoredQuote(
            quote_id=quote_id, tenant=tenant, intake=intake,
            amount_minor=quote.final_minor, currency=intake["currency"],
            expires_at=expires_at, engine=response["engine"]))
        return response

    def create_booking(self, body: dict, *, idempotency_key: Optional[str],
                       tenant: str, market: str,
                       now: Optional[datetime] = None) -> dict:
        """Idempotent booking creation. Replays return the stored result
        with NO duplicate event; in-flight duplicates conflict."""
        now = _utc(now)
        req = validate_booking_request(body, idempotency_key=idempotency_key)
        key = f"partner-booking:{tenant}:{req['idempotency_key']}"
        claim = self._guard.claim(key)
        if claim.state == "completed":
            return dict(claim.result)
        if not claim.acquired:
            raise PartnerFlowError(
                f"booking command {req['idempotency_key']} already in "
                "flight — conflict, not duplicate")
        try:
            result = self._create_booking(req, tenant=tenant, market=market,
                                          now=now)
        except Exception:
            self._guard.fail(key)
            raise
        self._guard.complete(key, result)
        return result

    def _create_booking(self, req: dict, *, tenant: str, market: str,
                        now: datetime) -> dict:
        quote = self._quotes.get(req["quote_id"])
        if quote is None:
            raise PartnerFlowError(
                f"unknown quote {req['quote_id']} — unpriced demand is "
                "never farmed")
        if quote.tenant != tenant:
            raise PartnerFlowError("cross-tenant quote use refused")
        if quote.expires_at <= now:
            raise PartnerFlowError(f"quote {quote.quote_id} expired")
        if quote.currency != MARKET_CURRENCY.get(market):
            raise PartnerFlowError(
                f"quote currency {quote.currency} does not match market "
                f"{market} — never converted")
        booking_id = "bk_" + uuid.uuid5(
            _NS, f"booking:{quote.quote_id}:{req['correlation_id']}").hex[:24]
        booking = StoredBooking(
            booking_id=booking_id, tenant=tenant, quote_id=quote.quote_id,
            correlation_id=req["correlation_id"],
            amount_minor=quote.amount_minor, currency=quote.currency,
            status="created", created_at=now)
        self._bookings.put(booking)
        self._emit(topic=BOOKING_CREATED, tenant=tenant,
                   key=booking_id,
                   payload={"booking_id": booking_id,
                            "quote_id": quote.quote_id,
                            "amount_minor": booking.amount_minor,
                            "currency": booking.currency},
                   now=now)
        return {"booking_id": booking_id, "status": "created",
                "tenant": tenant}

    def assign_trip(self, *, tenant: str, booking_id: str, driver_id: str,
                    vehicle_plate: str,
                    now: Optional[datetime] = None) -> dict:
        """Dispatch assigned a driver. Idempotent on the same assignment;
        reassignment to a DIFFERENT driver is a conflict, not an event."""
        now = _utc(now)
        booking = self._require_booking(tenant, booking_id)
        if booking.status == "assigned":
            if booking.driver_id == driver_id:
                return {"booking_id": booking_id, "status": "assigned",
                        "driver_id": driver_id}
            raise PartnerFlowError(
                f"booking {booking_id} already assigned to "
                f"{booking.driver_id} — reassignment needs a cancel first")
        if booking.status != "created":
            raise PartnerFlowError(
                f"booking {booking_id} is {booking.status}, cannot assign")
        self._bookings.put(replace(
            booking, status="assigned", driver_id=driver_id,
            vehicle_plate=vehicle_plate))
        self._emit(topic=TRIP_ASSIGNED, tenant=tenant, key=booking_id,
                   payload={"booking_id": booking_id,
                            "driver_id": driver_id,
                            "vehicle_plate": vehicle_plate},
                   now=now)
        return {"booking_id": booking_id, "status": "assigned",
                "driver_id": driver_id}

    def record_invoice_paid(self, *, tenant: str, booking_id: str,
                            invoice_id: str,
                            now: Optional[datetime] = None) -> dict:
        """Invoice settled. The amount is read from the STORED booking —
        the caller never supplies it. Idempotent per invoice id."""
        now = _utc(now)
        booking = self._require_booking(tenant, booking_id)
        if booking.invoice_id is not None:
            if booking.invoice_id == invoice_id:
                return {"booking_id": booking_id, "status": "paid",
                        "invoice_id": invoice_id,
                        "amount_minor": booking.amount_minor,
                        "currency": booking.currency}
            raise PartnerFlowError(
                f"booking {booking_id} already settled on invoice "
                f"{booking.invoice_id}")
        if booking.status != "assigned":
            raise PartnerFlowError(
                f"booking {booking_id} is {booking.status} — only an "
                "assigned trip can settle")
        self._bookings.put(replace(booking, status="paid",
                                   invoice_id=invoice_id))
        self._emit(topic=INVOICE_PAID, tenant=tenant, key=invoice_id,
                   payload={"invoice_id": invoice_id,
                            "booking_id": booking_id,
                            "amount_minor": booking.amount_minor,
                            "currency": booking.currency},
                   now=now)
        return {"booking_id": booking_id, "status": "paid",
                "invoice_id": invoice_id,
                "amount_minor": booking.amount_minor,
                "currency": booking.currency}

    def _require_booking(self, tenant: str, booking_id: str) -> StoredBooking:
        booking = self._bookings.get(booking_id)
        if booking is None or booking.tenant != tenant:
            raise PartnerFlowError(f"unknown booking {booking_id}")
        return booking


@dataclass(frozen=True)
class _FakeQuote:
    """Minimal stand-in letting build_quote_response re-render a stored
    quote on the retry path (same fields it reads from a real Quote)."""
    final_minor: int
    currency: str

    @property
    def ctx(self):
        return self
