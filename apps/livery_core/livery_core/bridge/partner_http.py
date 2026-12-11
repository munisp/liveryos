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
                "/api/ops/invoices/paid": "ops.billing"}
OPS_ROUTES = {"/api/ops/trips/assign", "/api/ops/invoices/paid"}

STATUS = {
    200: "200 OK", 400: "400 Bad Request", 401: "401 Unauthorized",
    403: "403 Forbidden", 404: "404 Not Found", 405: "405 Method Not Allowed",
    409: "409 Conflict", 500: "500 Internal Server Error",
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
                     now: Optional[Callable] = None) -> Callable:
    """Build the WSGI app. `tenants` maps tenant slug -> market ("PT"/"NG").
    `api_keys` enables the X-Api-Key farm-in path (None = Bearer-only).
    `now` is injectable for tests (same discipline as JwksVerifier)."""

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
        except FederationError as e:
            raise _HttpError(401, "bad_token", str(e))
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

    def app(environ, start_response):
        method = environ.get("REQUEST_METHOD", "")
        path = environ.get("PATH_INFO", "")
        try:
            if path not in ROUTE_SCOPES:
                raise _HttpError(404, "not_found", f"no route {path}")
            if method != "POST":
                raise _HttpError(405, "method_not_allowed",
                                 f"{method} not allowed on {path}")
            tenant, market = authenticate(environ, path)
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
        except _HttpError as e:
            status, payload = e.status, {"error": {"code": e.code,
                                                   "message": e.message}}
        except (BridgeError, PartnerFlowError) as e:
            msg = str(e)
            conflict = ("already" in msg or "in-flight" in msg
                        or "cannot assign" in msg
                        or "only an assigned trip" in msg)
            status = 409 if conflict else 400
            payload = {"error": {"code": "refused", "message": msg}}
        body_out = json.dumps(payload).encode()
        start_response(STATUS[status], [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(body_out)))])
        return [body_out]

    return app
