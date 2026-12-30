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

import pytest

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
    status, body = call(app, "/api/partner/quotes", QUOTE_PT, tok=token())
    assert status == 200
    assert body["amount_minor"] == 2450 and body["currency"] == "EUR"
    assert body["quote_id"].startswith("q_")


def test_booking_happy_path_and_http_replay_idempotent():
    app, outbox = make_app()
    _, q = call(app, "/api/partner/quotes", QUOTE_PT, tok=token())
    req = {"quote_id": q["quote_id"],
           "correlation_id": QUOTE_PT["correlation_id"]}
    s1, b1 = call(app, "/api/partner/bookings", req, tok=token(), idem="k-1")
    s2, b2 = call(app, "/api/partner/bookings", req, tok=token(), idem="k-1")
    assert s1 == s2 == 200
    assert b1 == b2 and b1["status"] == "created"
    assert len(outbox) == 1  # replay did not duplicate the event


def test_missing_bearer_refused():
    app, _ = make_app()
    status, body = call(app, "/api/partner/quotes", QUOTE_PT)
    assert status == 401 and body["error"]["code"] == "missing_credentials"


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
    status, body = call(app, "/api/partner/quotes", QUOTE_PT,
                        tok=f"{h}.{p2}.{s}")
    assert status == 401 and body["error"]["code"] == "bad_token"


@pytest.mark.parametrize("tok", ["not.a.token", "garbage", "!!.??.**"])
def test_malformed_bearer_refused_not_crashed(tok):
    app, _ = make_app()
    status, body = call(app, "/api/partner/quotes", QUOTE_PT, tok=tok)
    assert status == 401 and body["error"]["code"] == "bad_token"


def test_wrong_role_refused():
    app, _ = make_app()
    status, body = call(app, "/api/partner/quotes", QUOTE_PT,
                        tok=token(role="supply_fleet"))
    assert status == 403 and body["error"]["code"] == "federation_refused"


def test_unknown_tenant_refused_not_black_holed():
    app, _ = make_app()
    status, body = call(app, "/api/partner/quotes", QUOTE_PT,
                        tok=token(org_id="unknown-org"))
    assert status == 403 and body["error"]["code"] == "unknown_tenant"


def test_bad_json_refused():
    app, _ = make_app()
    status, body = call(app, "/api/partner/quotes", tok=token(),
                        raw=b"{not json")
    assert status == 400 and body["error"]["code"] == "bad_json"


def test_currency_fence_over_http():
    app, _ = make_app()
    status, body = call(app, "/api/partner/quotes",
                        dict(QUOTE_PT, currency="NGN"), tok=token())
    assert status == 400
    assert "never converts" in body["error"]["message"]


def test_unknown_route_and_method():
    app, _ = make_app()
    assert call(app, "/nope", QUOTE_PT, tok=token())[0] == 404
    assert call(app, "/api/partner/quotes", tok=token(),
                method="GET")[0] == 405


def test_cross_tenant_booking_refused():
    app, _ = make_app()
    _, q = call(app, "/api/partner/quotes", QUOTE_PT, tok=token())
    status, body = call(
        app, "/api/partner/bookings",
        {"quote_id": q["quote_id"],
         "correlation_id": QUOTE_PT["correlation_id"]},
        tok=token(org_id="lagos_vip"), idem="k-9")
    assert status == 400
    assert "cross-tenant" in body["error"]["message"] or \
        "unknown quote" in body["error"]["message"]


# --- X-Api-Key farm-in path (what CE's client.go actually sends) ---------

from livery_core.onboarding.apikeys import (  # noqa: E402
    InMemoryApiKeyStore, issue_key)


def make_app_with_keys():
    app, outbox = make_app()
    return app, outbox


def keyed_app(key_scopes=("quotes.request", "bookings.create"),
              tenant="lisboa_prime"):
    store = InMemoryApiKeyStore()
    plaintext, _ = issue_key(store, tenant=tenant, label="ce-farm-in",
                             scopes=frozenset(key_scopes))
    outbox = []
    flow = PartnerFlow(
        estimator=lambda p, d: Estimation(base_minor=2450,
                                          pickup_lat=0.0, pickup_lng=0.0),
        guard=IdempotencyGuard(InMemoryIdemStore()),
        quote_store=InMemoryQuoteStore(),
        booking_store=InMemoryBookingStore(),
        outbox_sink=outbox.append)
    v, _ = test_jwks.verifier()
    app = make_partner_app(
        flow=flow, claims_verifier=v.verify, allowed_issuers=ISSUERS,
        tenants=TENANTS, api_keys=store,
        now=lambda: datetime.fromtimestamp(test_jwks.NOW, tz=timezone.utc))
    return app, plaintext, outbox


def call_keyed(app, path, body, key, idem=None):
    payload = json.dumps(body).encode()
    environ = {"REQUEST_METHOD": "POST", "PATH_INFO": path,
               "CONTENT_LENGTH": str(len(payload)),
               "wsgi.input": io.BytesIO(payload),
               "HTTP_X_API_KEY": key}
    if idem:
        environ["HTTP_IDEMPOTENCY_KEY"] = idem
    captured = {}

    def start_response(status, headers):
        captured["status"] = status

    out = b"".join(app(environ, start_response))
    return int(captured["status"].split()[0]), json.loads(out)


def test_api_key_happy_path_quote_and_booking():
    app, key, outbox = keyed_app()
    s, q = call_keyed(app, "/api/partner/quotes", QUOTE_PT, key)
    assert s == 200 and q["amount_minor"] == 2450
    s, b = call_keyed(app, "/api/partner/bookings",
                      {"quote_id": q["quote_id"],
                       "correlation_id": QUOTE_PT["correlation_id"]},
                      key, idem="k-1")
    assert s == 200 and b["status"] == "created"
    assert len(outbox) == 1


def test_api_key_scope_enforced_per_route():
    store = InMemoryApiKeyStore()
    quotes_only, _ = issue_key(store, tenant="lisboa_prime", label="qo",
                               scopes=frozenset({"quotes.request"}))
    outbox = []
    flow = PartnerFlow(
        estimator=lambda p, d: Estimation(base_minor=2450,
                                          pickup_lat=0.0, pickup_lng=0.0),
        guard=IdempotencyGuard(InMemoryIdemStore()),
        quote_store=InMemoryQuoteStore(),
        booking_store=InMemoryBookingStore(),
        outbox_sink=outbox.append)
    v, _ = test_jwks.verifier()
    app = make_partner_app(
        flow=flow, claims_verifier=v.verify, allowed_issuers=ISSUERS,
        tenants=TENANTS, api_keys=store,
        now=lambda: datetime.fromtimestamp(test_jwks.NOW, tz=timezone.utc))
    s, _ = call_keyed(app, "/api/partner/quotes", QUOTE_PT, quotes_only)
    assert s == 200
    s, body = call_keyed(app, "/api/partner/bookings", {}, quotes_only,
                         idem="k-2")
    assert s == 403 and body["error"]["code"] == "bad_api_key"
    assert "bookings.create" in body["error"]["message"]


def test_unknown_api_key_refused():
    app, _, _ = keyed_app()
    s, body = call_keyed(app, "/api/partner/quotes", QUOTE_PT, "liv_nope")
    assert s == 403 and body["error"]["code"] == "bad_api_key"


def test_api_key_tenant_fence():
    # a lagos_vip key quoting in EUR hits the currency fence (NG market)
    app, key, _ = keyed_app(tenant="lagos_vip")
    s, body = call_keyed(app, "/api/partner/quotes", QUOTE_PT, key)
    assert s == 400 and "never converts" in body["error"]["message"]


# --- ops routes (supply-side: dispatch assign, billing settle) -----------

def ops_app():
    store = InMemoryApiKeyStore()
    partner_key, _ = issue_key(store, tenant="lisboa_prime", label="ce",
                               scopes=frozenset({"quotes.request",
                                                 "bookings.create"}))
    ops_key, _ = issue_key(store, tenant="lisboa_prime", label="bench",
                           scopes=frozenset({"ops.dispatch", "ops.billing"}))
    outbox = []
    flow = PartnerFlow(
        estimator=lambda p, d: Estimation(base_minor=2450,
                                          pickup_lat=0.0, pickup_lng=0.0),
        guard=IdempotencyGuard(InMemoryIdemStore()),
        quote_store=InMemoryQuoteStore(),
        booking_store=InMemoryBookingStore(),
        outbox_sink=outbox.append)
    v, _ = test_jwks.verifier()
    app = make_partner_app(
        flow=flow, claims_verifier=v.verify, allowed_issuers=ISSUERS,
        tenants=TENANTS, api_keys=store,
        now=lambda: datetime.fromtimestamp(test_jwks.NOW, tz=timezone.utc))
    return app, partner_key, ops_key, outbox


def book_via_partner(app, partner_key):
    _, q = call_keyed(app, "/api/partner/quotes", QUOTE_PT, partner_key)
    _, b = call_keyed(app, "/api/partner/bookings",
                      {"quote_id": q["quote_id"],
                       "correlation_id": QUOTE_PT["correlation_id"]},
                      partner_key, idem="ops-k1")
    return b["booking_id"]


def test_ops_full_lifecycle_over_http():
    app, partner_key, ops_key, outbox = ops_app()
    booking_id = book_via_partner(app, partner_key)
    s, a = call_keyed(app, "/api/ops/trips/assign",
                      {"booking_id": booking_id, "driver_id": "drv_1",
                       "vehicle_plate": "12-AB-34"}, ops_key)
    assert s == 200 and a["status"] == "assigned"
    s, p = call_keyed(app, "/api/ops/invoices/paid",
                      {"booking_id": booking_id, "invoice_id": "inv_1"},
                      ops_key)
    assert s == 200 and p["amount_minor"] == 2450 and p["currency"] == "EUR"
    assert [r.type for r in outbox] == [
        "booking.created", "trip.assigned", "invoice.paid"]


def test_ops_scope_enforced():
    app, partner_key, ops_key, _ = ops_app()
    booking_id = book_via_partner(app, partner_key)
    # the partner key must NOT drive ops
    s, body = call_keyed(app, "/api/ops/trips/assign",
                         {"booking_id": booking_id, "driver_id": "d",
                          "vehicle_plate": "p"}, partner_key)
    assert s == 403 and "ops.dispatch" in body["error"]["message"]
    # and the ops key must NOT book demand
    s, body = call_keyed(app, "/api/partner/bookings", {}, ops_key, idem="x")
    assert s == 403 and "bookings.create" in body["error"]["message"]


def test_ops_bearer_refused():
    app, _, _, _ = ops_app()
    status, body = call(app, "/api/ops/trips/assign",
                        {"booking_id": "bk", "driver_id": "d",
                         "vehicle_plate": "p"}, tok=token())
    assert status == 401


def test_ops_settle_before_assign_409():
    app, partner_key, ops_key, _ = ops_app()
    booking_id = book_via_partner(app, partner_key)
    s, body = call_keyed(app, "/api/ops/invoices/paid",
                         {"booking_id": booking_id, "invoice_id": "inv_1"},
                         ops_key)
    assert s == 409
