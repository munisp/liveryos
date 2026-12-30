"""Serve the partner API over HTTP(S) (stdlib wsgiref — zero deps).

This is the endpoint CE's partnerbridge client calls in the live pair
test and in the compose stack:

    LIVERYOS_JWKS_URL=http://keycloak:8080/realms/liveryos/protocol/openid-connect/certs \
    LIVERYOS_ALLOWED_ISSUERS=http://keycloak:8080/realms/liveryos \
    python3 scripts/serve_partner_api.py  # listens on :8090

Auth is fail-closed: requests without a Keycloak-issued RS256 token whose
claims pass federation validation are refused. Estimator is the fixed
dev estimator until the Valhalla adapter is wired behind the same
interface.

Emit side (Phase AF): when LIVERYOS_CE_WEBHOOK_URL and
LIVERYOS_WEBHOOK_SECRET are set, every outbox event is ALSO delivered to
CE's /webhooks/liveryos via the real adapters/outbox drain discipline
(at-least-once, backoff, dead-letter LOUDLY to the log). Without them the
outbox only logs — honest, labeled, never pretending delivery happened.

TLS (Phase AF): LIVERYOS_TLS_CERT/LIVERYOS_TLS_KEY wrap the socket in
TLS — CE's client refuses non-https base URLs, so the live pair test
(and production) must serve TLS. Without them, plain HTTP (dev only,
and the log says so).
"""

import json
import os
import ssl
import sys
import threading
import time
from pathlib import Path
from wsgiref.simple_server import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]
                       / "apps" / "livery_core"))

from livery_core.adapters.outbox import (dispatch_batch,  # noqa: E402
                                         webhook_deliver)
from livery_core.bridge import (Estimation, InMemoryBookingStore,  # noqa: E402
                                InMemoryQuoteStore, JwksVerifier,
                                PartnerFlow, make_partner_app)
from livery_core.bridge.erp_sync import ErpSync, bench_poster  # noqa: E402
from livery_core.bridge.partner_api import (PartnerApiError,  # noqa: E402
                                            road_km, validate_quote_request)
from livery_core.funds.idempotency import (IdempotencyGuard,  # noqa: E402
                                           InMemoryIdemStore)

DEV_BASE_MINOR = int(os.environ.get("LIVERYOS_DEV_BASE_MINOR", "2450"))
# Per-market dev price, e.g. "PT:9500,NG:4500000" (EUR 95 / NGN 45,000);
# markets not listed use LIVERYOS_DEV_BASE_MINOR.
DEV_BASE_BY_MARKET = {
    m.strip(): int(v) for m, _, v in (
        e.partition(":") for e in
        os.environ.get("LIVERYOS_DEV_BASE_MINOR_BY_MARKET", "").split(","))
    if m.strip() and v.strip().isdigit()}
# Per-market price per road kilometre (2026-12-16), e.g. "PT:400,NG:100000" (EUR 4 / NGN 1,000 a km),
# added to the market's base when CE sends the trip's end points. Without them the base alone is the price.
DEV_PER_KM_BY_MARKET = {
    m.strip(): int(v) for m, _, v in (
        e.partition(":") for e in
        os.environ.get("LIVERYOS_DEV_PER_KM_MINOR_BY_MARKET", "").split(","))
    if m.strip() and v.strip().isdigit()}
_pricing = threading.local()   # market + trip of the quote being priced (per request thread)


class DevPricedFlow(PartnerFlow):
    """PartnerFlow whose dev estimator knows the tenant's market (each market gets its own price in its
    own currency) and, when CE sends them, the trip's end points (price by distance)."""

    def request_quote(self, body, *, market, **kw):
        try:
            intake = validate_quote_request(body, tenant_market=market)
            km = road_km(intake["pickup_point"], intake["dropoff_point"])
        except PartnerApiError:
            km = 0.0      # the flow below validates again and refuses the request itself
        _pricing.market, _pricing.km = market, km
        try:
            return super().request_quote(body, market=market, **kw)
        finally:
            _pricing.market, _pricing.km = "", 0.0


def dev_base_minor() -> int:
    market = getattr(_pricing, "market", "")
    base = DEV_BASE_BY_MARKET.get(market, DEV_BASE_MINOR)
    distance = DEV_PER_KM_BY_MARKET.get(market, 0) * getattr(_pricing, "km", 0.0)
    return base + int(round(distance / 100.0)) * 100     # whole currency units: EUR 90, not EUR 90.10
PORT = int(os.environ.get("PORT", "8090"))


def build_outbox_sink(store=None):
    """outbox_sink: durable when a SqliteSeamStore is wired, else memory."""
    if store is not None:
        def sink(row):
            store.put_event(row)
            print(f"[outbox] queued {row.type} {row.event_id} (durable)",
                  flush=True)
        return sink
    pending, lock = [], threading.Lock()
    def sink(row):
        with lock:
            pending.append(row)
        print(f"[outbox] queued {row.type} {row.event_id} (in-memory — "
              "a restart loses this)", flush=True)
    sink.pending, sink.lock = pending, lock
    return sink


def drain_loop(source, deliver, store=None, interval=0.5):
    """At-least-once drain: dispatch_batch owns backoff/dead-letter.
    With a durable store, each row's state is persisted after the batch
    — a crash mid-cycle replays the event (at-least-once, CE dedupes)."""
    while True:
        if store is not None:
            batch = store.pending_events()
        else:
            with source.lock:
                batch = [r for r in source.pending if r.pending]
        if batch:
            summary = dispatch_batch(batch, deliver)
            if store is not None:
                for r in batch:
                    store.update_event(r)
            else:
                with source.lock:
                    for r in batch:
                        if not r.pending:
                            source.pending.remove(r)
            for e in summary.errors:
                print(f"[outbox] {e}", flush=True)
            if summary.dead_lettered:
                print(f"[outbox] DEAD-LETTERED {summary.dead_lettered} "
                      "event(s) — operator action required "
                      "(/api/ops/outbox/dead-letters)", flush=True)
        time.sleep(interval)


def main():
    jwks_url = os.environ.get("LIVERYOS_JWKS_URL")
    issuers = os.environ.get("LIVERYOS_ALLOWED_ISSUERS", "")
    if not jwks_url or not issuers:
        sys.exit("LIVERYOS_JWKS_URL and LIVERYOS_ALLOWED_ISSUERS are "
                 "required — an unauthenticated partner API is an attack "
                 "surface, not a dev convenience")
    tenants = dict(t.split(":", 1) for t in os.environ.get(
        "LIVERYOS_TENANTS", "lisboa_prime:PT,lagos_vip:NG").split(","))

    # Phase AJ: LIVERYOS_DB_PATH switches every seam store (quotes,
    # bookings, idempotency keys, API keys, outbox) to one durable
    # SQLite file — a restart no longer forgets issued keys, in-flight
    # bookings, or undelivered events. Unset = in-memory, logged loudly.
    db_path = os.environ.get("LIVERYOS_DB_PATH", "")
    seam = None
    if db_path:
        from livery_core.bridge.persist import (BookingStoreView,
                                                IdemStoreView,
                                                QuoteStoreView,
                                                SqliteSeamStore)
        seam = SqliteSeamStore(db_path)
        quote_store, booking_store = (QuoteStoreView(seam),
                                      BookingStoreView(seam))
        idem_store, api_keys = IdemStoreView(seam), seam
        print(f"[persist] seam stores durable at {db_path} (sqlite, WAL)",
              flush=True)
    else:
        from livery_core.onboarding.apikeys import InMemoryApiKeyStore
        quote_store, booking_store = (InMemoryQuoteStore(),
                                      InMemoryBookingStore())
        idem_store, api_keys = InMemoryIdemStore(), InMemoryApiKeyStore()
        print("[persist] LIVERYOS_DB_PATH unset — quotes/bookings/keys/"
              "outbox are IN-MEMORY; a restart loses them (dev only)",
              flush=True)

    sink = build_outbox_sink(seam)
    # ERPNext hand-off: every farmed-in booking also becomes a draft Sales
    # Order + Livery Ride on the bench (ops' desk). Off unless configured.
    erp_url = os.environ.get("LIVERYOS_ERP_URL", "")
    erp_key = os.environ.get("LIVERYOS_ERP_API_KEY", "")
    erp_secret = os.environ.get("LIVERYOS_ERP_API_SECRET", "")
    if erp_url and erp_key and erp_secret:
        def enrich(payload):
            quote = quote_store.get(payload.get("quote_id", ""))
            booking = booking_store.get(payload["booking_id"])
            intake = (quote.intake or {}) if quote else {}
            return {"pickup_at": intake.get("pickup_at", ""),
                    "pickup_address": intake.get("pickup", ""),
                    "dropoff_address": intake.get("dropoff", ""),
                    "correlation_id": booking.correlation_id if booking
                    else ""}
        erp = ErpSync(bench_poster(
            erp_url, erp_key, erp_secret,
            host_header=os.environ.get("LIVERYOS_ERP_SITE", "")),
            enrich=enrich).start()
        base_sink = sink

        def sink(row, _base=base_sink, _erp=erp):
            _base(row)
            _erp.offer(row)
        if hasattr(base_sink, "pending"):      # in-memory drain reads these
            sink.pending, sink.lock = base_sink.pending, base_sink.lock
        print(f"[erp] farm-in bookings -> {erp_url}", flush=True)
    else:
        print("[erp] LIVERYOS_ERP_URL/_API_KEY/_API_SECRET unset — "
              "bookings are NOT copied to ERPNext", flush=True)
    flow = DevPricedFlow(
        estimator=lambda p, d: Estimation(base_minor=dev_base_minor(),
                                          pickup_lat=0.0, pickup_lng=0.0),
        guard=IdempotencyGuard(idem_store),
        quote_store=quote_store,
        booking_store=booking_store,
        outbox_sink=sink)

    ce_webhook = os.environ.get("LIVERYOS_CE_WEBHOOK_URL", "")
    webhook_secret = os.environ.get("LIVERYOS_WEBHOOK_SECRET", "")
    if ce_webhook and webhook_secret:
        deliver = webhook_deliver(ce_webhook, webhook_secret)
        threading.Thread(target=drain_loop,
                         args=(sink, deliver),
                         kwargs={"store": seam}, daemon=True).start()
        print(f"[outbox] draining to {ce_webhook} (HMAC-signed, "
              "at-least-once)", flush=True)
    else:
        print("[outbox] LIVERYOS_CE_WEBHOOK_URL/LIVERYOS_WEBHOOK_SECRET "
              "unset — events are LOGGED, not delivered (honest degrade)",
              flush=True)

    # X-Api-Key farm-in path (CE's client.go sends X-Api-Key). Dev keys
    # come from LIVERYOS_DEV_API_KEYS="plaintext:tenant:scope1,scope2;..."
    # — seeded idempotently (INSERT OR REPLACE by hash), so restarts do
    # not duplicate; production issues keys via onboarding.issue_key.
    for spec in filter(None, os.environ.get(
            "LIVERYOS_DEV_API_KEYS", "").split(";")):
        plaintext, tenant, scopes = spec.split(":")
        from livery_core.onboarding.apikeys import ApiKey, _hash
        from datetime import datetime, timezone
        api_keys.put(ApiKey(key_id="dev-" + tenant,
                            key_hash=_hash(plaintext), tenant=tenant,
                            label="dev", scopes=frozenset(scopes.split(",")),
                            created_at=datetime.now(timezone.utc)))
        print(f"[keys] dev key for tenant {tenant} scopes {scopes}",
              flush=True)

    # Fleets Concierge Engine sets up for its own businesses (one fleet +
    # one scoped key each). Off unless LIVERYOS_PROVISION_SECRET is set.
    provision_secret = os.environ.get("LIVERYOS_PROVISION_SECRET", "")
    fleets = None
    if provision_secret:
        from livery_core.bridge.fleets import FleetRegistry, InMemoryFleetStore
        fleets = FleetRegistry(tenants, seam if seam is not None
                               else InMemoryFleetStore(), api_keys)
        print(f"[fleets] POST /api/platform/fleets live; "
              f"{len(tenants) - len(fleets.static)} Concierge fleets loaded",
              flush=True)
    else:
        print("[fleets] LIVERYOS_PROVISION_SECRET unset — Concierge cannot "
              "set up fleets (route absent)", flush=True)

    verifier = JwksVerifier(jwks_url)
    app = make_partner_app(flow=flow, claims_verifier=verifier.verify,
                           allowed_issuers=frozenset(issuers.split(",")),
                           tenants=tenants, api_keys=api_keys,
                           outbox_store=seam, fleets=fleets,
                           provision_secret=provision_secret)
    httpd = make_server("0.0.0.0", PORT, app)
    cert, key = (os.environ.get("LIVERYOS_TLS_CERT", ""),
                 os.environ.get("LIVERYOS_TLS_KEY", ""))
    scheme = "http"
    if cert and key:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
        scheme = "https"
    else:
        print("[tls] LIVERYOS_TLS_CERT/KEY unset — plain HTTP; CE's client "
              "refuses non-https, so this mode is dev-only", flush=True)
    print(f"partner API on {scheme}://0.0.0.0:{PORT} (jwks {jwks_url})",
          flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
