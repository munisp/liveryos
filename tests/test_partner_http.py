"""Partner HTTP adapter tests (Phase AC).

The WSGI surface CE actually calls: real JWKS-verified Bearer auth (the
Phase Z verifier + test keypair), federation claims -> tenant/market,
PartnerFlow underneath. Fail-closed on every leg: no bearer, forged
token, wrong role, unknown org, currency drift — all refused in JSON.
"""

import io
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

import test_jwks  # noqa: E402  (shared embedded RSA test keypair)

from livery_core.bridge import (  # noqa: E402
    Estimation, InMemoryBookingStore, InMemoryQuoteStore, PartnerFlow)
from livery_core.bridge.partner_http import make_partner_app  # noqa: E402
from livery_core.funds.idempotency import (  # noqa: E402
    IdempotencyGuard, InMemoryIdemStore)

NOW = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
TENANTS = {"lisboa_prime": "PT", "lagos_vip": "NG"}
ISSUERS = frozenset({test_jwks.ISSUER})

QUOTE_PT = {
    "pickup": "R. Augusta 120, Lisboa",
    "dropoff": "Aeroporto Humberto Delgado",
    "pickup_at": "2026-12-12T09:30:00Z",
    "passengers": 2, "service_type": "transport", "currency": "EUR",
    "correlation_id": "sr_00000000-0000-4000-8000-000000000001",
}


def make_app(est_base=2450):
    outbox = []
    flow = PartnerFlow(
        estimator=lambda p, d: Estimation(base_minor=est_base,
                                          pickup_lat=0.0, pickup_lng=0.0),
        guard=IdempotencyGuard(InMemoryIdemStore()),
        quote_store=InMemoryQuoteStore(),
        booking_store=InMemoryBookingStore(),
        outbox_sink=outbox.append)
    v, _ = test_jwks.verifier()
    app = make_partner_app(
        flow=flow, claims_verifier=v.verify, allowed_issuers=ISSUERS,
        tenants=TENANTS,
        now=lambda: datetime.fromtimestamp(test_jwks.NOW,
                                           tz=timezone.utc))
    return app, outbox


def token(org_id="lisboa_prime", **over):
    claims = test_jwks.valid_claims(org_id=org_id, **over)
    return test_jwks.make_token(claims)


def call(app, path, body=None, tok=None, method="POST", idem=None,
         raw=None):
    payload = raw if raw is not None else json.dumps(body or {}).encode()
    environ = {
        "REQUEST_METHOD": method, "PATH_INFO": path,
        "CONTENT_LENGTH": str(len(payload)),
        "wsgi.input": io.BytesIO(payload),
    }
    if tok:
        environ["HTTP_AUTHORIZATION"] = f"Bearer {tok}"
    if idem:
        environ["HTTP_IDEMPOTENCY_KEY"] = idem
    captured = {}

    def start_response(status, headers):
        captured["status"] = status

    out = b"".join(app(environ, start_response))
    return int(captured["status"].split()[0]), json.loads(out)


def test_quote_happy_path_real_signed_token():
    app, _ = make_app()
    status, body = call(app, "/partner/v1/quotes", QUOTE_PT, tok=token())
    assert status == 200
    assert body["amount_minor"] == 2450 and body["currency"] == "EUR"
    assert body["quote_id"].startswith("q_")


def test_booking_happy_path_and_http_replay_idempotent():
    app, outbox = make_app()
    _, q = call(app, "/partner/v1/quotes", QUOTE_PT, tok=token())
    req = {"quote_id": q["quote_id"],
           "correlation_id": QUOTE_PT["correlation_id"]}
    s1, b1 = call(app, "/partner/v1/bookings", req, tok=token(), idem="k-1")
    s2, b2 = call(app, "/partner/v1/bookings", req, tok=token(), idem="k-1")
    assert s1 == s2 == 200
    assert b1 == b2 and b1["status"] == "created"
    assert len(outbox) == 1  # replay did not duplicate the event


def test_missing_bearer_refused():
    app, _ = make_app()
    status, body = call(app, "/partner/v1/quotes", QUOTE_PT)
    assert status == 401 and body["error"]["code"] == "missing_bearer"


def test_forged_token_refused():
    app, _ = make_app()
    good = token()
    h, p, s = good.split(".")
    import base64
    pad = "=" * (-len(p) % 4)
    forged = json.loads(base64.urlsafe_b64decode(p + pad))
    forged["org_id"] = "attacker-org"
    p2 = base64.urlsafe_b64encode(
        json.dumps(forged, separators=(",", ":")).encode()
    ).rstrip(b"=").decode()
    status, body = call(app, "/partner/v1/quotes", QUOTE_PT,
                        tok=f"{h}.{p2}.{s}")
    assert status == 401 and body["error"]["code"] == "bad_token"


def test_wrong_role_refused():
    app, _ = make_app()
    status, body = call(app, "/partner/v1/quotes", QUOTE_PT,
                        tok=token(role="supply_fleet"))
    assert status == 403 and body["error"]["code"] == "federation_refused"


def test_unknown_tenant_refused_not_black_holed():
    app, _ = make_app()
    status, body = call(app, "/partner/v1/quotes", QUOTE_PT,
                        tok=token(org_id="unknown-org"))
    assert status == 403 and body["error"]["code"] == "unknown_tenant"


def test_bad_json_refused():
    app, _ = make_app()
    status, body = call(app, "/partner/v1/quotes", tok=token(),
                        raw=b"{not json")
    assert status == 400 and body["error"]["code"] == "bad_json"


def test_currency_fence_over_http():
    app, _ = make_app()
    status, body = call(app, "/partner/v1/quotes",
                        dict(QUOTE_PT, currency="NGN"), tok=token())
    assert status == 400
    assert "never converts" in body["error"]["message"]


def test_unknown_route_and_method():
    app, _ = make_app()
    assert call(app, "/nope", QUOTE_PT, tok=token())[0] == 404
    assert call(app, "/partner/v1/quotes", tok=token(),
                method="GET")[0] == 405


def test_cross_tenant_booking_refused():
    app, _ = make_app()
    _, q = call(app, "/partner/v1/quotes", QUOTE_PT, tok=token())
    status, body = call(
        app, "/partner/v1/bookings",
        {"quote_id": q["quote_id"],
         "correlation_id": QUOTE_PT["correlation_id"]},
        tok=token(org_id="lagos_vip"), idem="k-9")
    assert status == 400
    assert "cross-tenant" in body["error"]["message"] or \
        "unknown quote" in body["error"]["message"]
