"""API/SDK key issuance for tenant integrations.

Same discipline as the widget EmbedKey store: the plaintext key is shown
ONCE at issuance; only the sha256 hash is stored. Rotation has an explicit
grace window (old key keeps working until it expires — no surprise 401s for
deployed integrations), and revocation is immediate.

SDKConfig generates the exact configuration an integrator needs — endpoint,
market, currency, scopes — so onboarding a system (API/SDK) is a one-call
operation with no hand-assembled configs.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

DEFAULT_ROTATION_GRACE = timedelta(hours=24)
KEY_PREFIX = "lvy_"


class ApiKeyError(RuntimeError):
    pass


@dataclass(frozen=True)
class ApiKey:
    key_id: str
    key_hash: str                     # sha256 only — plaintext never stored
    tenant: str
    label: str
    scopes: frozenset
    created_at: datetime
    expires_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    grace_until: Optional[datetime] = None   # rotation grace for old key

    def active(self, now: datetime) -> bool:
        if self.revoked_at is not None:
            return False
        if self.expires_at is not None and now >= self.expires_at:
            return False
        return True

    def in_grace(self, now: datetime) -> bool:
        return (self.grace_until is not None
                and self.revoked_at is None
                and now < self.grace_until)


@dataclass(frozen=True)
class SDKConfig:
    endpoint: str
    market: str
    currency: str
    scopes: tuple
    docs_path: str = "/docs"
    events_path: str = "/events"


def _hash(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode()).hexdigest()


def issue_key(store: "ApiKeyStore", *, tenant: str, label: str,
              scopes: frozenset, ttl: Optional[timedelta] = None,
              now: Optional[datetime] = None) -> "tuple[str, ApiKey]":
    """Issue a key. Returns (plaintext, record) — plaintext is shown ONCE."""
    if not tenant:
        raise ApiKeyError("tenant required")
    if not scopes:
        raise ApiKeyError("scopes required — a key with all-access by "
                          "default is how breaches happen")
    now = now or datetime.now(timezone.utc)
    plaintext = KEY_PREFIX + secrets.token_urlsafe(32)
    rec = ApiKey(
        key_id=secrets.token_hex(8), key_hash=_hash(plaintext),
        tenant=tenant, label=label or "default", scopes=frozenset(scopes),
        created_at=now, expires_at=(now + ttl) if ttl else None)
    store.put(rec)
    return plaintext, rec


def sdk_config(*, tenant: str, market: str, base_url: str,
               scopes: frozenset) -> SDKConfig:
    """One-call integrator config — no hand-assembled endpoint guesses."""
    if market not in ("PT", "NG"):
        raise ApiKeyError(f"market must be PT or NG, got {market!r}")
    if not base_url.startswith("https://"):
        raise ApiKeyError("SDK endpoint must be https — keys over plaintext "
                          "HTTP is not a deployment, it is a leak")
    return SDKConfig(endpoint=base_url.rstrip("/"), market=market,
                     currency={"PT": "EUR", "NG": "NGN"}[market],
                     scopes=tuple(sorted(scopes)))


class ApiKeyStore:
    """Store contract. Production: Postgres; tests: InMemoryApiKeyStore."""

    def put(self, key: ApiKey) -> None: ...
    def by_hash(self, key_hash: str) -> Optional[ApiKey]: ...
    def for_tenant(self, tenant: str) -> list: ...
    def revoke(self, key_id: str, now: datetime) -> ApiKey: ...

    # shared logic ---------------------------------------------------------
    def validate(self, plaintext: str, *, scope: str,
                 now: Optional[datetime] = None) -> ApiKey:
        """Resolve + validate a presented key for a scope. Raises on any
        doubt — an API key error must fail CLOSED."""
        now = now or datetime.now(timezone.utc)
        rec = self.by_hash(_hash(plaintext))
        if rec is None:
            raise ApiKeyError("unknown key")
        if rec.revoked_at is not None:
            raise ApiKeyError("key revoked")
        if rec.expires_at is not None and now >= rec.expires_at:
            raise ApiKeyError("key expired")
        if scope not in rec.scopes:
            raise ApiKeyError(f"key lacks scope {scope!r}")
        return rec

    def rotate(self, old_plaintext: str, *, label: str, scopes: frozenset,
               grace: timedelta = DEFAULT_ROTATION_GRACE,
               ttl: Optional[timedelta] = None,
               now: Optional[datetime] = None) -> "tuple[str, ApiKey]":
        """Issue a successor key; the old key enters a grace window instead
        of dying instantly — deployed integrations get time to roll over."""
        now = now or datetime.now(timezone.utc)
        old = self.by_hash(_hash(old_plaintext))
        if old is None:
            raise ApiKeyError("unknown key — cannot rotate what we never "
                              "issued")
        if old.revoked_at is not None:
            raise ApiKeyError("cannot rotate a revoked key")
        grace_rec = ApiKey(
            key_id=old.key_id, key_hash=old.key_hash, tenant=old.tenant,
            label=old.label, scopes=old.scopes, created_at=old.created_at,
            expires_at=old.expires_at, revoked_at=None,
            grace_until=now + grace)
        self.put(grace_rec)
        return issue_key(self, tenant=old.tenant, label=label,
                         scopes=scopes, ttl=ttl, now=now)


class InMemoryApiKeyStore(ApiKeyStore):
    def __init__(self):
        self._by_hash: "dict[str, ApiKey]" = {}

    def put(self, key: ApiKey) -> None:
        self._by_hash[key.key_hash] = key

    def by_hash(self, key_hash: str) -> Optional[ApiKey]:
        return self._by_hash.get(key_hash)

    def for_tenant(self, tenant: str) -> list:
        return [k for k in self._by_hash.values() if k.tenant == tenant]

    def revoke(self, key_id: str, now: datetime) -> ApiKey:
        for h, k in list(self._by_hash.items()):
            if k.key_id == key_id:
                if k.revoked_at is not None:
                    raise ApiKeyError("already revoked")
                rec = ApiKey(key_id=k.key_id, key_hash=h, tenant=k.tenant,
                             label=k.label, scopes=k.scopes,
                             created_at=k.created_at,
                             expires_at=k.expires_at, revoked_at=now,
                             grace_until=k.grace_until)
                self._by_hash[h] = rec
                return rec
        raise ApiKeyError(f"unknown key_id {key_id!r}")
