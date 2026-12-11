"""JWKS federation verifier — the real signature check behind
ConciergeBridge's injectable claims_verifier.

Until now federation claims were validated STRUCTURALLY (issuer allowlist,
role, org, expiry) with signature verification delegated to "the gateway".
That is one deployment assumption too many: a misrouted token or a gateway
config drift would let forged claims onboard a demand partner. This module
verifies RS256 JWTs IN-PROCESS against the realm's JWKS, so the seam is
secure by construction, not by deployment discipline.

Zero dependencies: RS256 is RSA PKCS#1 v1.5 over SHA-256 — verifiable with
bigint arithmetic. CI must not need cryptography/PyJWT to prove the seam.

Fail-closed rules:
- alg must be RS256 (alg=none and HS-confusion are attack classes, not
  configuration options).
- Unknown kid triggers ONE JWKS refresh (key rotation), then refuses.
- exp/iat/nbf enforced; tokens older than max_token_age refused.
- A realm that cannot serve keys = no federation, never open federation.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

from .concierge_bridge import BridgeError

ALG = "RS256"
MAX_TOKEN_AGE_SECONDS = 3600
CLOCK_SKEW_SECONDS = 30

# DigestInfo prefix for SHA-256 (RFC 8017, PKCS#1 v1.5)
_SHA256_DIGESTINFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


class FederationError(BridgeError):
    pass


def _b64url_decode(value: str) -> bytes:
    pad = "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(value + pad)
    except Exception as e:  # malformed base64 is a refusal, not a crash
        raise FederationError(f"malformed base64url segment: {e}")


def _int_from_b64url(value: str) -> int:
    return int.from_bytes(_b64url_decode(value), "big")


def rs256_verify(n: int, e: int, signature: bytes, message: bytes) -> bool:
    """RSA PKCS#1 v1.5 signature check over SHA-256(message)."""
    k = (n.bit_length() + 7) // 8
    if len(signature) != k:
        return False
    m = pow(int.from_bytes(signature, "big"), e, n)
    em = m.to_bytes(k, "big")
    digest = hashlib.sha256(message).digest()
    t = _SHA256_DIGESTINFO_PREFIX + digest
    # EM = 0x00 || 0x01 || PS (0xff, >= 8 bytes) || 0x00 || T
    if not em.startswith(b"\x00\x01"):
        return False
    sep = em.find(b"\x00", 2)
    if sep < 10:  # at least 8 bytes of PS
        return False
    return em[2:sep] == b"\xff" * (sep - 2) and em[sep + 1:] == t


@dataclass(frozen=True)
class Jwk:
    kid: str
    n: int
    e: int

    @classmethod
    def parse(cls, data: dict) -> "Jwk":
        if data.get("kty") != "RSA":
            raise FederationError(f"unsupported kty {data.get('kty')!r}")
        kid = str(data.get("kid", ""))
        if not kid:
            raise FederationError("JWK without kid — untraceable signing key")
        return cls(kid=kid, n=_int_from_b64url(data["n"]),
                   e=_int_from_b64url(data["e"]))


FetchJson = Callable[[str], dict]


def _default_fetch(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=5) as r:
        return json.load(r)


class JwksVerifier:
    """Verifies Keycloak-issued RS256 JWTs against a realm JWKS."""

    def __init__(self, jwks_url: str, *, fetch: Optional[FetchJson] = None,
                 now: Optional[Callable[[], float]] = None):
        if not jwks_url or not jwks_url.startswith(("https://", "http://")):
            raise FederationError(
                "jwks_url required — federation without a key source fails "
                "closed")
        self._url = jwks_url
        self._fetch = fetch or _default_fetch
        self._now = now or time.time
        self._keys: dict[str, Jwk] = {}
        self._loaded = False

    def _refresh(self) -> None:
        doc = self._fetch(self._url)
        keys = doc.get("keys")
        if not isinstance(keys, list) or not keys:
            raise FederationError("JWKS document has no keys")
        parsed = {}
        for raw in keys:
            jwk = Jwk.parse(raw)
            parsed[jwk.kid] = jwk
        self._keys = parsed
        self._loaded = True

    def _key_for(self, kid: str) -> Jwk:
        if not self._loaded:
            self._refresh()
        key = self._keys.get(kid)
        if key is None:
            self._refresh()  # rotation: one refresh, then refuse
            key = self._keys.get(kid)
        if key is None:
            raise FederationError(f"unknown kid {kid!r} after JWKS refresh")
        return key

    def verify(self, token: str) -> dict:
        """Verify signature + temporal claims; return the claims dict.
        Structural federation rules (issuer, role, org) are enforced by
        validate_federation_claims downstream."""
        parts = token.split(".")
        if len(parts) != 3:
            raise FederationError("not a compact JWS (3 segments required)")
        header = json.loads(_b64url_decode(parts[0]))
        if header.get("alg") != ALG:
            raise FederationError(
                f"alg {header.get('alg')!r} refused — RS256 only")
        kid = str(header.get("kid", ""))
        if not kid:
            raise FederationError("token header missing kid")
        key = self._key_for(kid)
        signing_input = f"{parts[0]}.{parts[1]}".encode()
        signature = _b64url_decode(parts[2])
        if not rs256_verify(key.n, key.e, signature, signing_input):
            raise FederationError("bad token signature")
        claims = json.loads(_b64url_decode(parts[1]))
        now = self._now()
        exp = claims.get("exp")
        if not isinstance(exp, (int, float)) or now > exp + CLOCK_SKEW_SECONDS:
            raise FederationError("token expired")
        iat = claims.get("iat")
        if not isinstance(iat, (int, float)):
            raise FederationError("token missing iat")
        if exp - iat > MAX_TOKEN_AGE_SECONDS + CLOCK_SKEW_SECONDS:
            raise FederationError(
                f"token lifetime {exp - iat}s exceeds {MAX_TOKEN_AGE_SECONDS}s")
        if now < iat - CLOCK_SKEW_SECONDS:
            raise FederationError("token issued in the future")
        nbf = claims.get("nbf")
        if isinstance(nbf, (int, float)) and now < nbf - CLOCK_SKEW_SECONDS:
            raise FederationError("token not yet valid (nbf)")
        return claims
