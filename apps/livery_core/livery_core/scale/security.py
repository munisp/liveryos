"""Security headers + CORS policy — applied at every HTTP edge.

One canonical builder so the PWA, driver app, booking widget, corporate
portal, and partner APIs all emit identical hardening headers. If a new
edge is added and does not use this builder, that is a finding in review.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SecurityHeaders:
    """OWASP baseline for every response. Values are deliberately strict;
    loosening one is a code-review decision, not a config typo."""
    headers: tuple                # tuple of (name, value)

    @staticmethod
    def baseline(*, frame_ancestors: str = "'none'") -> "SecurityHeaders":
        return SecurityHeaders(headers=(
            ("Strict-Transport-Security",
             "max-age=63072000; includeSubDomains; preload"),
            ("X-Content-Type-Options", "nosniff"),
            ("X-Frame-Options", "DENY" if frame_ancestors == "'none'"
             else "SAMEORIGIN"),
            ("Referrer-Policy", "strict-origin-when-cross-origin"),
            ("Permissions-Policy",
             "camera=(), microphone=(), geolocation=(self)"),
            ("Content-Security-Policy",
             "default-src 'self'; "
             "img-src 'self' data:; "
             "style-src 'self' 'unsafe-inline'; "
             f"frame-ancestors {frame_ancestors}; "
             "base-uri 'none'; form-action 'self'"),
            ("Cross-Origin-Opener-Policy", "same-origin"),
            ("Cross-Origin-Resource-Policy", "same-origin"),
        ))

    @staticmethod
    def widget(tenant_origin: str) -> "SecurityHeaders":
        """Booking widget is embedded on tenant sites — frame-ancestors
        must name the tenant origin explicitly. Never '*'."""
        if not tenant_origin.startswith("https://"):
            raise ValueError("widget frame ancestor must be https")
        return SecurityHeaders.baseline(frame_ancestors=tenant_origin)


@dataclass(frozen=True)
class CorsPolicy:
    """Explicit origin allowlist per surface. Wildcards are rejected —
    a wildcard CORS on an authenticated endpoint is a session-theft
    vector."""
    allowed_origins: frozenset
    allow_credentials: bool = True

    def __post_init__(self):
        if "*" in self.allowed_origins:
            raise ValueError("wildcard CORS origin refused — enumerate "
                             "tenant origins explicitly")
        for o in self.allowed_origins:
            if not o.startswith("https://"):
                raise ValueError(f"CORS origin {o!r} must be https")
        if self.allow_credentials and len(self.allowed_origins) == 0:
            raise ValueError("credentialed CORS with no origins is "
                             "a deny-all misconfiguration")

    def allows(self, origin: str) -> bool:
        return origin in self.allowed_origins

    def response_headers(self, origin: str) -> dict:
        if not self.allows(origin):
            return {}             # no CORS headers = browser blocks
        h = {"Access-Control-Allow-Origin": origin,
             "Vary": "Origin",
             "Access-Control-Allow-Methods": "GET, POST, PATCH, DELETE",
             "Access-Control-Allow-Headers":
                 "Authorization, Content-Type, X-Api-Key",
             "Access-Control-Max-Age": "600"}
        if self.allow_credentials:
            h["Access-Control-Allow-Credentials"] = "true"
        return h
