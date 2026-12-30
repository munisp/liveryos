"""Concierge sets up a fleet + key for each of its businesses.

POST /api/platform/fleets: guarded by the provisioning secret, adds the
fleet to the served tenants at once (and after a restart), issues a key
scoped to quotes + bookings, revokes the previous one on a retry, and
never lets a business claim LiveryOS's own fleets or another's fleet.
"""

import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_jwks  # noqa: E402

from livery_core.bridge import (  # noqa: E402
    Estimation, InMemoryBookingStore, InMemoryQuoteStore, PartnerFlow)
from livery_core.bridge.fleets import FleetRegistry, InMemoryFleetStore  # noqa: E402
from livery_core.bridge.partner_http import make_partner_app  # noqa: E402
from livery_core.bridge.persist import SqliteSeamStore  # noqa: E402
from livery_core.funds.idempotency import (  # noqa: E402
    IdempotencyGuard, InMemoryIdemStore)
from livery_core.onboarding.apikeys import InMemoryApiKeyStore  # noqa: E402

SECRET = "test-provision-secret"
QUOTE = {"pickup": "R. Augusta 120, Lisboa", "dropoff": "Aeroporto",
         "pickup_at": "2026-12-12T09:30:00Z", "passengers": 2,
         "service_type": "transport", "currency": "EUR",
         "correlation_id": "sr_00000000-0000-4000-8000-000000000009"}
BODY = {"fleet_id": "ce_tejo_cars", "name": "Tejo Cars", "market": "PT",
        "ce_business_id": "8d0c7f3e-0000-4000-8000-000000000001"}


def make_app(keys=None, store=None, tenants=None, secret=SECRET):
    tenants = tenants if tenants is not None else {"lisboa_prime": "PT",
                                                   "lagos_vip": "NG"}
    keys = keys or InMemoryApiKeyStore()
    reg = FleetRegistry(tenants, store or InMemoryFleetStore(), keys)
    flow = PartnerFlow(
        estimator=lambda p, d: Estimation(base_minor=6000, pickup_lat=0.0,
                                          pickup_lng=0.0),
        guard=IdempotencyGuard(InMemoryIdemStore()),
        quote_store=InMemoryQuoteStore(), booking_store=InMemoryBookingStore(),
        outbox_sink=lambda row: None)
    v, _ = test_jwks.verifier()
    app = make_partner_app(flow=flow, claims_verifier=v.verify,
                           allowed_issuers=frozenset({test_jwks.ISSUER}),
                           tenants=tenants, api_keys=keys, fleets=reg,
                           provision_secret=secret, log=lambda e: None)
    return app, tenants, keys


def call(app, path, body, headers=None, method="POST"):
    raw = json.dumps(body).encode()
    env = {"REQUEST_METHOD": method, "PATH_INFO": path,
           "CONTENT_LENGTH": str(len(raw)), "wsgi.input": io.BytesIO(raw)}
    env.update(headers or {})
    got = {}

    def start_response(status, hdrs):
        got["status"] = status

    out = b"".join(app(env, start_response))
    return int(got["status"].split()[0]), json.loads(out)


def provision(app, body=BODY, key=SECRET):
    return call(app, "/api/platform/fleets", body, {"HTTP_X_PROVISION_KEY": key})


def test_new_fleet_is_served_at_once_with_its_own_key():
    app, tenants, _ = make_app()
    st, out = provision(app)
    assert st == 200 and out["created"] is True
    assert out["market"] == "PT" and tenants["ce_tejo_cars"] == "PT"
    assert out["api_key"] and sorted(out["scopes"]) == ["bookings.create",
                                                        "quotes.request"]
    st, q = call(app, "/api/partner/quotes", QUOTE,
                 {"HTTP_X_API_KEY": out["api_key"]})
    assert st == 200 and q["currency"] == "EUR"


def test_key_cannot_reach_ops_routes():
    app, _, _ = make_app()
    _, out = provision(app)
    st, _ = call(app, "/api/ops/health", {}, {"HTTP_X_API_KEY": out["api_key"]},
                 method="GET")
    assert st == 403


def test_wrong_or_missing_secret_refused():
    app, tenants, _ = make_app()
    assert provision(app, key="nope")[0] == 401
    assert provision(app, key="")[0] == 401
    assert "ce_tejo_cars" not in tenants


def test_route_absent_without_secret():
    app, _, _ = make_app(secret="")
    assert provision(app)[0] == 404


def test_retry_rekeys_and_revokes_the_old_key():
    app, _, _ = make_app()
    _, first = provision(app)
    st, second = provision(app)
    assert st == 200 and second["created"] is False
    assert second["api_key"] != first["api_key"]
    assert call(app, "/api/partner/quotes", QUOTE,
                {"HTTP_X_API_KEY": first["api_key"]})[0] == 403
    assert call(app, "/api/partner/quotes", QUOTE,
                {"HTTP_X_API_KEY": second["api_key"]})[0] == 200


def test_cannot_claim_liveryos_or_another_business_fleet():
    app, _, _ = make_app()
    assert provision(app, {**BODY, "fleet_id": "lisboa_prime"})[0] == 409
    provision(app)
    other = {**BODY, "ce_business_id": "someone-else"}
    assert provision(app, other)[0] == 409
    assert provision(app, {**BODY, "market": "NG"})[0] == 409


def test_bad_input_refused():
    app, _, _ = make_app()
    for bad in ({**BODY, "fleet_id": "Bad Id!"}, {**BODY, "market": "US"},
                {**BODY, "name": ""}, {**BODY, "ce_business_id": ""}):
        assert provision(app, bad)[0] == 400
    st, _ = call(app, "/api/platform/fleets", BODY,
                 {"HTTP_X_PROVISION_KEY": SECRET}, method="GET")
    assert st == 405


def test_fleets_and_keys_survive_a_restart(tmp_path):
    db = str(tmp_path / "seam.db")
    seam = SqliteSeamStore(db)
    app, _, _ = make_app(keys=seam, store=seam)
    _, out = provision(app)
    seam2 = SqliteSeamStore(db)
    app2, tenants2, _ = make_app(keys=seam2, store=seam2)
    assert tenants2["ce_tejo_cars"] == "PT"
    assert call(app2, "/api/partner/quotes", QUOTE,
                {"HTTP_X_API_KEY": out["api_key"]})[0] == 200
