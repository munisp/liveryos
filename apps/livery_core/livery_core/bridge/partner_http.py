"""Partner HTTP adapter — the CE-facing REST surface of the seam (Phase AC).

Framework-free WSGI (stdlib only — CI installs nothing but pytest): the
Frappe/bench layer or any wsgiref/gunicorn server can host this unchanged.

    POST /api/partner/quotes    QuoteRequest  -> Quote    (CE client.go)
    POST /api/partner/bookings  BookingRequest -> Booking (+ Idempotency-Key)

Authn/z (fail closed, same discipline as the rest of the seam). TWO
credential kinds, matching what CE actually sends:
- X-Api-Key: <scoped partner key> — the farm-in path. Validated against
  the injected ApiKeyStore with the scope the route requires
  (quotes.request / bookings.create); the key's tenant is the LiveryOS
  tenant. Unknown/revoked/expired/under-scoped -> 401/403.
- Authorization: Bearer <RS256 JWT> — the federation path. Verified by
  the injected claims verifier (JwksVerifier in prod), then
  validate_federation_claims (issuer allowlist, role=demand_partner, org
  identity). The LiveryOS tenant is the claims' org_id.
- Neither present -> 401. Unknown tenant (either path) -> 403: demand
  for a tenant we do not serve is refused, never black-holed.

Errors are JSON {error: {code, message}}; 4xx = caller's problem
(validation, auth, conflict), never a silent 500 for known refusals.
"""

from __future__ import annotations

import json
from typing import Callable, Dict, Optional

from ..onboarding.apikeys import ApiKeyError, ApiKeyStore
from .concierge_bridge import BridgeError, validate_federation_claims
from .jwks import FederationError
from .partner_flow import PartnerFlow, PartnerFlowError

ROLE = "demand_partner"
ROUTE_SCOPES = {"/api/partner/quotes": "quotes.request",
                "/api/partner/bookings": "bookings.create",
                # supply-side ops (bench/dispatch/billing calls these —
                # X-Api-Key only, federation tokens are demand-side)
                "/api/ops/trips/assign": "ops.dispatch",
                "/api/ops/invoices/paid": "ops.billing",
                # operator surface (Phase AK/AL): health, outbox
                # inspection and dead-letter requeue — X-Api-Key only
                "/api/ops/health": "ops.admin",
                "/api/ops/outbox/stats": "ops.admin",
                "/api/ops/outbox/dead-letters": "ops.admin",
                "/api/ops/outbox/requeue": "ops.admin"}
FLEETS_ROUTE = "/api/platform/fleets"
OPS_ROUTES = {p for p in ROUTE_SCOPES if p.startswith("/api/ops/")}
ROUTE_METHODS = {"/api/ops/health": "GET",
                 "/api/ops/outbox/stats": "GET",
                 "/api/ops/outbox/dead-letters": "GET",
                 "/api/ops/outbox/requeue": "POST"}

STATUS = {
    200: "200 OK", 400: "400 Bad Request", 401: "401 Unauthorized",
    403: "403 Forbidden", 404: "404 Not Found", 405: "405 Method Not Allowed",
    409: "409 Conflict", 500: "500 Internal Server Error",
    503: "503 Service Unavailable",
}


class _HttpError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _b64url_json(segment: str) -> dict:
    import base64
    pad = "=" * (-len(segment) % 4)
    return json.loads(base64.urlsafe_b64decode(segment + pad))


def make_partner_app(*, flow: PartnerFlow,
                     claims_verifier: Callable[[str], dict],
                     allowed_issuers: frozenset,
                     tenants: Dict[str, str],
                     api_keys: Optional[ApiKeyStore] = None,
                     now: Optional[Callable] = None,
                     outbox_store=None,
                     started_at: Optional[float] = None,
                     log: Optional[Callable[[dict], None]] = None,
                     fleets=None,
                     provision_secret: str = ""
                     ) -> Callable:
    """Build the WSGI app. `tenants` maps tenant slug -> market ("PT"/"NG").
    `api_keys` enables the X-Api-Key farm-in path (None = Bearer-only).
    `now` is injectable for tests (same discipline as JwksVerifier).
    `outbox_store` (SqliteSeamStore) enables the ops.admin routes —
    without it they return 503 (honest: nothing to inspect in memory).
    `log` receives one structured dict per request (Phase AL).
    `fleets` (FleetRegistry) + `provision_secret` enable
    POST /api/platform/fleets, which Concierge Engine calls to set up a
    business's own fleet and key; without both the route does not exist."""

    import time as _time
    import uuid as _uuid
    t0 = started_at if started_at is not None else _time.time()

    def emit(entry: dict) -> None:
        if log is not None:
            log(entry)
        else:
            print(json.dumps(entry, sort_keys=True), flush=True)

    def resolve_tenant(tenant: str) -> tuple[str, str]:
        market = tenants.get(tenant)
        if market is None:
            raise _HttpError(403, "unknown_tenant",
                             f"org {tenant!r} is not a served tenant — "
                             "refused, not black-holed")
        return tenant, market

    def authenticate(environ, path: str) -> tuple[str, str]:
        api_key = environ.get("HTTP_X_API_KEY", "")
        if path in OPS_ROUTES and not api_key:
            raise _HttpError(401, "missing_credentials",
                             "ops routes require X-Api-Key")
        if api_key:
            if api_keys is None:
                raise _HttpError(401, "api_key_not_accepted",
                                 "this edge does not accept partner keys")
            try:
                rec = api_keys.validate(api_key, scope=ROUTE_SCOPES[path],
                                        now=now() if now else None)
            except ApiKeyError as e:
                raise _HttpError(403, "bad_api_key", str(e))
            return resolve_tenant(rec.tenant)
        header = environ.get("HTTP_AUTHORIZATION", "")
        if not header.startswith("Bearer "):
            raise _HttpError(401, "missing_credentials",
                             "X-Api-Key or Authorization: Bearer required")
        token = header[len("Bearer "):]
        try:
            claims = claims_verifier(token)
        except (FederationError, ValueError) as e:
            # ValueError: a token that is not even a JWS (bad base64/JSON) is a 401, not a crash.
            raise _HttpError(401, "bad_token", str(e) or "malformed token")
        # kid lives in the JWS header; merge so federation validation and
        # the audit trail see it (the header is signature-covered already).
        try:
            claims = {**claims, "kid": _b64url_json(token.split(".")[0])
                      .get("kid", "")}
            fed = validate_federation_claims(
                claims, allowed_issuers=allowed_issuers, role=ROLE,
                now=now() if now else None)
        except BridgeError as e:
            raise _HttpError(403, "federation_refused", str(e))
        return resolve_tenant(fed.org_id)

    def read_body(environ) -> dict:
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            raise _HttpError(400, "bad_content_length", "bad Content-Length")
        raw = environ["wsgi.input"].read(length) if length else b""
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError as e:
            raise _HttpError(400, "bad_json", f"body is not JSON: {e}")
        if not isinstance(body, dict):
            raise _HttpError(400, "bad_json", "body must be a JSON object")
        return body

    def provision_app(environ, start_response, method, corr):
        from .fleets import FleetError
        import hmac
        try:
            if method != "POST":
                raise _HttpError(405, "method_not_allowed",
                                 f"{method} not allowed on {FLEETS_ROUTE}")
            given = environ.get("HTTP_X_PROVISION_KEY", "")
            if not given or not hmac.compare_digest(
                    given.encode(), provision_secret.encode()):
                raise _HttpError(401, "bad_provision_key",
                                 "X-Provision-Key missing or wrong")
            try:
                status, payload = 200, fleets.provision(
                    read_body(environ), now=now() if now else None)
            except FleetError as e:
                raise _HttpError(e.status, e.code, e.message)
            emit({"kind": "fleet_provisioned", "correlation_id": corr,
                  "tenant": payload["fleet_id"], "market": payload["market"],
                  "created": payload["created"], "key_id": payload["key_id"]})
        except _HttpError as e:
            status, payload = e.status, {"error": {"code": e.code,
                                                   "message": e.message}}
            emit({"kind": "request", "correlation_id": corr,
                  "method": method, "path": FLEETS_ROUTE, "status": status,
                  "error": e.code})
        body_out = json.dumps(payload).encode()
        start_response(STATUS[status], [
            ("Content-Type", "application/json"),
            ("Cache-Control", "no-store"),
            ("X-Correlation-Id", corr),
            ("Content-Length", str(len(body_out)))])
        return [body_out]

    def app(environ, start_response):
        method = environ.get("REQUEST_METHOD", "")
        path = environ.get("PATH_INFO", "")
        # Phase AL: one correlation id per request — caller-supplied
        # (CE sends X-Correlation-Id) or minted here; echoed back so
        # logs on both sides join on the same value.
        corr = environ.get("HTTP_X_CORRELATION_ID") or _uuid.uuid4().hex[:16]
        tenant_for_log = None
        if path == FLEETS_ROUTE and fleets is not None and provision_secret:
            return provision_app(environ, start_response, method, corr)
        try:
            if path not in ROUTE_SCOPES:
                raise _HttpError(404, "not_found", f"no route {path}")
            want_method = ROUTE_METHODS.get(path, "POST")
            if method != want_method:
                raise _HttpError(405, "method_not_allowed",
                                 f"{method} not allowed on {path}")
            tenant, market = authenticate(environ, path)
            tenant_for_log = tenant
            if path == "/api/ops/health":
                result = {"status": "ok",
                          "uptime_s": int(_time.time() - t0),
                          "outbox": (outbox_store.outbox_stats()
                                     if outbox_store is not None
                                     else "in-memory (volatile)")}
            elif path == "/api/ops/outbox/stats":
                if outbox_store is None:
                    raise _HttpError(503, "no_outbox_store",
                                     "outbox is in-memory — nothing "
                                     "durable to inspect")
                result = outbox_store.outbox_stats()
            elif path == "/api/ops/outbox/dead-letters":
                if outbox_store is None:
                    raise _HttpError(503, "no_outbox_store",
                                     "outbox is in-memory — nothing "
                                     "durable to inspect")
                result = {"dead_letters": [
                    {"event_id": r.event_id, "type": r.type,
                     "tenant": r.tenant, "attempts": r.attempts,
                     "last_error": r.last_error,
                     "dead_lettered_at": r.dead_lettered_at.isoformat()}
                    for r in outbox_store.dead_letters()]}
            elif path == "/api/ops/outbox/requeue":
                if outbox_store is None:
                    raise _HttpError(503, "no_outbox_store",
                                     "outbox is in-memory — nothing "
                                     "durable to requeue")
                body = read_body(environ)
                event_id = str(body.get("event_id") or "")
                if not event_id:
                    raise _HttpError(400, "bad_request",
                                     "requeue requires event_id")
                if not outbox_store.requeue_event(event_id):
                    raise _HttpError(404, "not_found",
                                     f"no dead-lettered event {event_id!r}")
                result = {"requeued": event_id}
                emit({"kind": "outbox_requeue", "correlation_id": corr,
                      "tenant": tenant, "event_id": event_id})
            else:
                body = read_body(environ)
                if path.endswith("/quotes"):
                    result = flow.request_quote(body, tenant=tenant,
                                                market=market, rules=[])
                elif path.endswith("/bookings"):
                    result = flow.create_booking(
                        body, tenant=tenant, market=market,
                        idempotency_key=environ.get("HTTP_IDEMPOTENCY_KEY"))
                elif path.endswith("/trips/assign"):
                    for f in ("booking_id", "driver_id", "vehicle_plate"):
                        if not body.get(f):
                            raise _HttpError(400, "bad_request",
                                             f"assign requires {f}")
                    result = flow.assign_trip(
                        tenant=tenant, booking_id=str(body["booking_id"]),
                        driver_id=str(body["driver_id"]),
                        vehicle_plate=str(body["vehicle_plate"]))
                else:  # /api/ops/invoices/paid
                    for f in ("booking_id", "invoice_id"):
                        if not body.get(f):
                            raise _HttpError(400, "bad_request",
                                             f"settle requires {f}")
                    result = flow.record_invoice_paid(
                        tenant=tenant, booking_id=str(body["booking_id"]),
                        invoice_id=str(body["invoice_id"]))
            status, payload = 200, result
            emit({"kind": "request", "correlation_id": corr,
                  "method": method, "path": path, "status": status,
                  "tenant": tenant_for_log,
                  "booking_id": (result or {}).get("booking_id"),
                  "quote_id": (result or {}).get("quote_id")})
        except _HttpError as e:
            status, payload = e.status, {"error": {"code": e.code,
                                                   "message": e.message}}
            emit({"kind": "request", "correlation_id": corr,
                  "method": method, "path": path, "status": status,
                  "tenant": tenant_for_log, "error": e.code})
        except (BridgeError, PartnerFlowError) as e:
            msg = str(e)
            conflict = ("already" in msg or "in-flight" in msg
                        or "cannot assign" in msg
                        or "only an assigned trip" in msg)
            status = 409 if conflict else 400
            payload = {"error": {"code": "refused", "message": msg}}
            emit({"kind": "request", "correlation_id": corr,
                  "method": method, "path": path, "status": status,
                  "tenant": tenant_for_log, "error": "refused"})
        body_out = json.dumps(payload).encode()
        start_response(STATUS[status], [
            ("Content-Type", "application/json"),
            ("X-Correlation-Id", corr),
            ("Content-Length", str(len(body_out)))])
        return [body_out]

    return app
