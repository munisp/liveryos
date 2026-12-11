"""Serve the partner API over HTTP (stdlib wsgiref — zero deps).

This is the endpoint CE's partnerbridge client calls in the live pair
test and in the compose stack:

    LIVERYOS_JWKS_URL=http://keycloak:8080/realms/liveryos/protocol/openid-connect/certs \
    LIVERYOS_ALLOWED_ISSUERS=http://keycloak:8080/realms/liveryos \
    python3 scripts/serve_partner_api.py  # listens on :8090

Auth is fail-closed: requests without a Keycloak-issued RS256 token whose
claims pass federation validation are refused. Estimator is the fixed
dev estimator until the Valhalla adapter is wired behind the same
interface; the outbox prints (the compose stack swaps in the Postgres
drain + webhook_deliver).
"""

import json
import os
import sys
from pathlib import Path
from wsgiref.simple_server import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]
                       / "apps" / "livery_core"))

from livery_core.bridge import (Estimation, InMemoryBookingStore,  # noqa: E402
                                InMemoryQuoteStore, JwksVerifier,
                                PartnerFlow, make_partner_app)
from livery_core.funds.idempotency import (IdempotencyGuard,  # noqa: E402
                                           InMemoryIdemStore)

DEV_BASE_MINOR = int(os.environ.get("LIVERYOS_DEV_BASE_MINOR", "2450"))
PORT = int(os.environ.get("PORT", "8090"))


def main():
    jwks_url = os.environ.get("LIVERYOS_JWKS_URL")
    issuers = os.environ.get("LIVERYOS_ALLOWED_ISSUERS", "")
    if not jwks_url or not issuers:
        sys.exit("LIVERYOS_JWKS_URL and LIVERYOS_ALLOWED_ISSUERS are "
                 "required — an unauthenticated partner API is an attack "
                 "surface, not a dev convenience")
    tenants = dict(t.split(":", 1) for t in os.environ.get(
        "LIVERYOS_TENANTS", "lisboa_prime:PT,lagos_vip:NG").split(","))

    def log_outbox(row):
        print(f"[outbox] {row.type} {row.event_id} "
              f"{json.dumps(row.payload)}", flush=True)

    flow = PartnerFlow(
        estimator=lambda p, d: Estimation(base_minor=DEV_BASE_MINOR,
                                          pickup_lat=0.0, pickup_lng=0.0),
        guard=IdempotencyGuard(InMemoryIdemStore()),
        quote_store=InMemoryQuoteStore(),
        booking_store=InMemoryBookingStore(),
        outbox_sink=log_outbox)
    verifier = JwksVerifier(jwks_url)
    app = make_partner_app(flow=flow, claims_verifier=verifier.verify,
                           allowed_issuers=frozenset(issuers.split(",")),
                           tenants=tenants)
    print(f"partner API on :{PORT} (jwks {jwks_url})", flush=True)
    make_server("0.0.0.0", PORT, app).serve_forever()


if __name__ == "__main__":
    main()
