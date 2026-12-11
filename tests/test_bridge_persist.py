"""Phase AJ/AK/AL — seam durability + operator surface tests.

Phase AJ: SqliteSeamStore backs quotes, bookings, idempotency keys, API
keys and the outbox with one SQLite file — a partner-api restart loses
nothing. Each test restarts by building a FRESH store object over the
same file (the durable equivalent of a process bounce).

Phase AK: operator routes — /api/ops/outbox/stats, /dead-letters,
/requeue — behind ops.admin scope; requeue resurrects a dead letter.

Phase AL: /api/ops/health reports uptime + outbox counts; every
response echoes X-Correlation-Id (caller-supplied or minted).
"""

import io
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

import test_jwks  # noqa: E402

from livery_core.adapters.outbox import (  # noqa: E402
    DeliveryError, OutboxRow, dispatch_batch)
from livery_core.bridge import Estimation, PartnerFlow  # noqa: E402
from livery_core.bridge.partner_http import make_partner_app  # noqa: E402
from livery_core.bridge.persist import (  # noqa: E402
    BookingStoreView, IdemStoreView, QuoteStoreView, SqliteSeamStore)
from livery_core.funds.idempotency import IdempotencyGuard  # noqa: E402
from livery_core.onboarding.apikeys import issue_key  # noqa: E402

NOW = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
QUOTE_PT = {
    "pickup": "R. Augusta 120, Lisboa",
    "dropoff": "Aeroporto Humberto Delgado",
    "pickup_at": "2026-12-12T09:30:00Z",
    "passengers": 2, "service_type": "transport", "currency": "EUR",
    "correlation_id": "sr_00000000-0000-4000-8000-0000000000aj",
}


def seam(tmp_path, name="seam.db"):
    return SqliteSeamStore(str(tmp_path / name))


def flow_over(store):
    return PartnerFlow(
        estimator=lambda p, d: Estimation(base_minor=2450),
        guard=IdempotencyGuard(IdemStoreView(store)),
        quote_store=QuoteStoreView(store),
        booking_store=BookingStoreView(store),
        outbox_sink=store.put_event)


def test_quotes_bookings_survive_restart(tmp_path):
    s1 = seam(tmp_path)
    f1 = flow_over(s1)
    q = f1.request_quote(QUOTE_PT, tenant="lisboa_prime", market="PT",
                         rules=[], now=NOW)
    b = f1.create_booking({"quote_id": q["quote_id"],
                           "correlation_id": QUOTE_PT["correlation_id"]},
                          tenant="lisboa_prime", market="PT",
                          idempotency_key="k-aj-1", now=NOW)
    # restart: fresh objects, same file — booking + idem claim survive
    s2 = seam(tmp_path)
    f2 = flow_over(s2)
    replay = f2.create_booking(
        {"quote_id": q["quote_id"],
         "correlation_id": QUOTE_PT["correlation_id"]},
        tenant="lisboa_prime", market="PT", idempotency_key="k-aj-1",
        now=NOW)
    assert replay == b  # idempotent replay, not a duplicate
    assert s2.get_booking(b["booking_id"]).status == "created"
    # ops lifecycle continues seamlessly after the restart
    f2.assign_trip(tenant="lisboa_prime", booking_id=b["booking_id"],
                   driver_id="drv_1", vehicle_plate="PT-11-AA", now=NOW)
    f2.record_invoice_paid(tenant="lisboa_prime",
                           booking_id=b["booking_id"],
                           invoice_id="inv_aj", now=NOW)
    assert s2.get_booking(b["booking_id"]).status == "paid"


def test_api_keys_survive_restart(tmp_path):
    s1 = seam(tmp_path)
    plaintext, rec = issue_key(s1, tenant="lisboa_prime", label="ci",
                               scopes=frozenset({"quotes.request"}),
                               now=NOW)
    s2 = seam(tmp_path)
    got = s2.validate(plaintext, scope="quotes.request", now=NOW)
    assert got.key_id == rec.key_id
    s2.revoke(rec.key_id, NOW)
    s3 = seam(tmp_path)
    try:
        s3.validate(plaintext, scope="quotes.request", now=NOW)
        assert False, "revocation must survive restart"
    except Exception as e:
        assert "revoked" in str(e)


def test_outbox_survive_restart_and_requeue(tmp_path):
    s1 = seam(tmp_path)
    row = OutboxRow(event_id="evt_aj_1", type="booking.created",
                    tenant="lisboa_prime", payload={"booking_id": "bk_1"},
                    occurred_at=NOW)
    s1.put_event(row)
    # restart mid-drain: the pending event is still there
    s2 = seam(tmp_path)
    pend = s2.pending_events()
    assert [r.event_id for r in pend] == ["evt_aj_1"]
    # deliver fails to the cap -> dead-letter persists
    def fail(_):
        raise DeliveryError("subscriber down")
    s2.update_event(dispatch_one(s2, fail))
    for _ in range(7):
        batch = s2.pending_events()
        if not batch:
            break
        r = batch[0]
        dispatch_batch([r], fail)
        s2.update_event(r)
    assert s2.outbox_stats()["dead_lettered"] == 1
    s3 = seam(tmp_path)
    assert [r.event_id for r in s3.dead_letters()] == ["evt_aj_1"]
    # operator requeue -> delivered on the next drain
    assert s3.requeue_event("evt_aj_1") is True
    r = s3.pending_events()[0]
    dispatch_batch([r], lambda _: None)
    s3.update_event(r)
    assert s3.outbox_stats() == {"pending": 0, "delivered": 1,
                                 "dead_lettered": 0, "total": 1}


def dispatch_one(store, deliver):
    r = store.pending_events()[0]
    dispatch_batch([r], deliver)
    return r


# --- operator surface (AK/AL) ----------------------------------------------

def ops_app(tmp_path):
    store = seam(tmp_path)
    flow = flow_over(store)
    v, _ = test_jwks.verifier()
    logs = []
    from livery_core.onboarding.apikeys import ApiKey, _hash
    store.put(ApiKey(key_id="ops", key_hash=_hash("ops-key"),
                     tenant="lisboa_prime", label="ops",
                     scopes=frozenset({"ops.admin", "ops.dispatch",
                                       "ops.billing"}),
                     created_at=NOW))
    app = make_partner_app(
        flow=flow, claims_verifier=v.verify,
        allowed_issuers=frozenset({test_jwks.ISSUER}),
        tenants={"lisboa_prime": "PT"}, api_keys=store,
        now=lambda: datetime.fromtimestamp(test_jwks.NOW, tz=timezone.utc),
        outbox_store=store, log=logs.append)
    return app, store, logs


def call(app, path, body=None, method="GET", key="ops-key", corr=None):
    payload = json.dumps(body or {}).encode()
    env = {"REQUEST_METHOD": method, "PATH_INFO": path,
           "CONTENT_LENGTH": str(len(payload)),
           "wsgi.input": io.BytesIO(payload)}
    if key:
        env["HTTP_X_API_KEY"] = key
    if corr:
        env["HTTP_X_CORRELATION_ID"] = corr
    captured = {}

    def start_response(status, headers):
        captured["status"] = status
        captured["headers"] = dict(headers)

    out = b"".join(app(env, start_response))
    return int(captured["status"].split()[0]), json.loads(out), captured["headers"]


def test_health_reports_outbox_and_uptime(tmp_path):
    app, store, _ = ops_app(tmp_path)
    store.put_event(OutboxRow(event_id="e1", type="booking.created",
                              tenant="lisboa_prime", payload={},
                              occurred_at=NOW))
    status, body, headers = call(app, "/api/ops/health", corr="corr-123")
    assert status == 200
    assert body["status"] == "ok" and body["outbox"]["pending"] == 1
    assert headers["X-Correlation-Id"] == "corr-123"  # echoed (AL)


def test_ops_admin_scope_fenced(tmp_path):
    app, store, _ = ops_app(tmp_path)
    # no key at all
    status, body, _ = call(app, "/api/ops/health", key=None)
    assert status == 401
    # a real key with a DIFFERENT ops scope must still be refused:
    # validate() enforces the route's scope, not the caller's wishes
    from livery_core.onboarding.apikeys import ApiKey, _hash
    store.put(ApiKey(key_id="dispatch", key_hash=_hash("d-key"),
                     tenant="lisboa_prime", label="d",
                     scopes=frozenset({"ops.dispatch"}), created_at=NOW))
    status, body, _ = call(app, "/api/ops/outbox/stats", key="d-key")
    assert status == 403 and "ops.admin" in body["error"]["message"]


def test_dead_letters_listing_and_requeue_route(tmp_path):
    app, store, logs = ops_app(tmp_path)
    store.put_event(OutboxRow(event_id="evt_dead", type="booking.created",
                              tenant="lisboa_prime", payload={},
                              occurred_at=NOW, attempts=8,
                              last_error="subscriber down",
                              dead_lettered_at=NOW))
    status, body, _ = call(app, "/api/ops/outbox/dead-letters")
    assert status == 200
    assert body["dead_letters"][0]["event_id"] == "evt_dead"
    assert body["dead_letters"][0]["last_error"] == "subscriber down"
    status, body, _ = call(app, "/api/ops/outbox/requeue",
                           {"event_id": "evt_dead"}, method="POST")
    assert status == 200 and body["requeued"] == "evt_dead"
    assert store.outbox_stats()["pending"] == 1
    assert any(l["kind"] == "outbox_requeue" for l in logs)  # AL audit
    # requeueing a live event is a 404, not a silent no-op
    status, _, _ = call(app, "/api/ops/outbox/requeue",
                        {"event_id": "evt_dead"}, method="POST")
    assert status == 404


def test_ops_routes_refuse_bearer(tmp_path):
    app, _, _ = ops_app(tmp_path)
    claims = test_jwks.valid_claims(org_id="lisboa_prime")
    tok = test_jwks.make_token(claims)
    payload = b"{}"
    env = {"REQUEST_METHOD": "GET", "PATH_INFO": "/api/ops/health",
           "CONTENT_LENGTH": "2", "wsgi.input": io.BytesIO(payload),
           "HTTP_AUTHORIZATION": f"Bearer {tok}"}
    captured = {}
    out = b"".join(app(env, lambda s, h: captured.update(status=s)))
    assert captured["status"].startswith("401")


def test_no_store_ops_routes_503_honest(tmp_path):
    # in-memory wiring: ops admin routes must say so, not pretend
    flow = PartnerFlow(
        estimator=lambda p, d: Estimation(base_minor=2450),
        guard=IdempotencyGuard(__import__("livery_core.funds.idempotency",
                                          fromlist=["InMemoryIdemStore"])
                               .InMemoryIdemStore()),
        quote_store=__import__("livery_core.bridge",
                               fromlist=["InMemoryQuoteStore"])
        .InMemoryQuoteStore(),
        booking_store=__import__("livery_core.bridge",
                                 fromlist=["InMemoryBookingStore"])
        .InMemoryBookingStore(),
        outbox_sink=lambda r: None)
    from livery_core.onboarding.apikeys import (ApiKey,
                                                InMemoryApiKeyStore, _hash)
    keys = InMemoryApiKeyStore()
    keys.put(ApiKey(key_id="ops", key_hash=_hash("ops-key"),
                    tenant="lisboa_prime", label="ops",
                    scopes=frozenset({"ops.admin"}), created_at=NOW))
    v, _ = test_jwks.verifier()
    app = make_partner_app(
        flow=flow, claims_verifier=v.verify,
        allowed_issuers=frozenset({test_jwks.ISSUER}),
        tenants={"lisboa_prime": "PT"}, api_keys=keys,
        now=lambda: datetime.fromtimestamp(test_jwks.NOW, tz=timezone.utc))
    status, body, _ = call(app, "/api/ops/outbox/stats")
    assert status == 503 and body["error"]["code"] == "no_outbox_store"
    status, body, _ = call(app, "/api/ops/health")
    assert status == 200 and body["outbox"] == "in-memory (volatile)"
