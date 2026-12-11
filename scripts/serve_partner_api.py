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
from livery_core.funds.idempotency import (IdempotencyGuard,  # noqa: E402
                                           InMemoryIdemStore)

DEV_BASE_MINOR = int(os.environ.get("LIVERYOS_DEV_BASE_MINOR", "2450"))
PORT = int(os.environ.get("PORT", "8090"))


def build_outbox_sink(pending: list, lock: threading.Lock):
    def sink(row):
        with lock:
            pending.append(row)
        print(f"[outbox] queued {row.type} {row.event_id}", flush=True)
    return sink


def drain_loop(pending, lock, deliver, interval=0.5):
    """At-least-once drain: dispatch_batch owns backoff/dead-letter;
    delivered or dead-lettered rows leave the pending list."""
    while True:
        with lock:
            batch = [r for r in pending if r.pending]
        if batch:
            summary = dispatch_batch(batch, deliver)
            with lock:
                for r in batch:
                    if not r.pending:
                        pending.remove(r)
            for e in summary.errors:
                print(f"[outbox] {e}", flush=True)
            if summary.dead_lettered:
                print(f"[outbox] DEAD-LETTERED {summary.dead_lettered} "
                      "event(s) — operator action required", flush=True)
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

    pending, lock = [], threading.Lock()
    flow = PartnerFlow(
        estimator=lambda p, d: Estimation(base_minor=DEV_BASE_MINOR,
                                          pickup_lat=0.0, pickup_lng=0.0),
        guard=IdempotencyGuard(InMemoryIdemStore()),
        quote_store=InMemoryQuoteStore(),
        booking_store=InMemoryBookingStore(),
        outbox_sink=build_outbox_sink(pending, lock))

    ce_webhook = os.environ.get("LIVERYOS_CE_WEBHOOK_URL", "")
    webhook_secret = os.environ.get("LIVERYOS_WEBHOOK_SECRET", "")
    if ce_webhook and webhook_secret:
        deliver = webhook_deliver(ce_webhook, webhook_secret)
        threading.Thread(target=drain_loop, args=(pending, lock, deliver),
                         daemon=True).start()
        print(f"[outbox] draining to {ce_webhook} (HMAC-signed, "
              "at-least-once)", flush=True)
    else:
        print("[outbox] LIVERYOS_CE_WEBHOOK_URL/LIVERYOS_WEBHOOK_SECRET "
              "unset — events are LOGGED, not delivered (honest degrade)",
              flush=True)

    # X-Api-Key farm-in path (CE's client.go sends X-Api-Key). Dev keys
    # come from LIVERYOS_DEV_API_KEYS="plaintext:tenant:scope1,scope2;..."
    # — production swaps in the Postgres ApiKeyStore, same interface.
    from livery_core.onboarding.apikeys import (InMemoryApiKeyStore,
                                                issue_key)
    api_keys = InMemoryApiKeyStore()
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

    verifier = JwksVerifier(jwks_url)
    app = make_partner_app(flow=flow, claims_verifier=verifier.verify,
                           allowed_issuers=frozenset(issuers.split(",")),
                           tenants=tenants, api_keys=api_keys)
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
