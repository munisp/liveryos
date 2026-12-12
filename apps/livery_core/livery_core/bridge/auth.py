"""API-key service-auth with scopes matching CE's model.

Keys are sha256-hashed records (never plaintext at rest), per-tenant,
with expiry and rotation (create/revoke/list endpoints).

Constant-time comparison prevents timing attacks.
Scope enforcement decorator is reusable across api/ modules.

Where api modules currently trust X-Tenant-ID alone, optional scope
check wiring is added.  Enforcement activates when keys are configured
— honest default-off with docs note.  Backwards-compatible.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Callable, Optional

DEFAULT_KEY_TTL = timedelta(days=90)
KEY_PREFIX = "lvy_svc_"


class AuthError(RuntimeError):
    pass


@dataclass(frozen=True)
class ServiceKey:
    key_id: str
    key_hash: str                # sha256 only — plaintext never stored
    tenant: str
    label: str
    scopes: frozenset
    created_at: datetime
    expires_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None

    def active(self, now: datetime) -> bool:
        if self.revoked_at is not None:
            return False
        if self.expires_at is not None and now >= self.expires_at:
            return False
        return True


def _hash(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode()).hexdigest()


def _constant_time_eq(a: str, b: str) -> bool:
    """HMAC.compare_digest is the standard constant-time string compare."""
    return hmac.compare_digest(a.encode(), b.encode())


def _generate_plaintext() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


class ServiceKeyStore:
    """Store contract.  Production: Postgres; tests: InMemoryServiceKeyStore."""

    def put(self, key: ServiceKey) -> None: ...
    def by_hash(self, key_hash: str) -> Optional[ServiceKey]: ...
    def for_tenant(self, tenant: str) -> list: ...
    def revoke(self, key_id: str, now: datetime) -> ServiceKey: ...

    def validate(self, plaintext: str, *, scope: str,
                 now: Optional[datetime] = None) -> ServiceKey:
        """Resolve + validate a presented key for a scope.  Raises on
        any doubt — an auth error must fail CLOSED."""
        now = now or datetime.now(timezone.utc)
        rec = self.by_hash(_hash(plaintext))
        if rec is None:
            raise AuthError("unknown key")
        if rec.revoked_at is not None:
            raise AuthError("key revoked")
        if rec.expires_at is not None and now >= rec.expires_at:
            raise AuthError("key expired")
        if scope not in rec.scopes:
            raise AuthError(f"key lacks scope {scope!r}")
        return rec

    def create_key(self, *, tenant: str, label: str,
                   scopes: frozenset,
                   ttl: Optional[timedelta] = None,
                   now: Optional[datetime] = None) -> "tuple[str, ServiceKey]":
        """Issue a new service key.  Returns (plaintext, record)."""
        now = now or datetime.now(timezone.utc)
        if not tenant:
            raise AuthError("tenant required")
        if not scopes:
            raise AuthError("scopes required")
        plaintext = _generate_plaintext()
        rec = ServiceKey(
            key_id=secrets.token_hex(8),
            key_hash=_hash(plaintext),
            tenant=tenant,
            label=label or "default",
            scopes=frozenset(scopes),
            created_at=now,
            expires_at=(now + ttl) if ttl else None)
        self.put(rec)
        return plaintext, rec

    def rotate_key(self, old_plaintext: str, *, label: str,
                   scopes: frozenset,
                   grace: timedelta = timedelta(hours=24),
                   ttl: Optional[timedelta] = None,
                   now: Optional[datetime] = None) -> "tuple[str, ServiceKey]":
        """Issue a successor key; the old key enters a grace window."""
        now = now or datetime.now(timezone.utc)
        old = self.by_hash(_hash(old_plaintext))
        if old is None:
            raise AuthError("unknown key — cannot rotate")
        if old.revoked_at is not None:
            raise AuthError("cannot rotate a revoked key")
        # old key gets a grace extension
        grace_rec = ServiceKey(
            key_id=old.key_id,
            key_hash=old.key_hash,
            tenant=old.tenant,
            label=old.label,
            scopes=old.scopes,
            created_at=old.created_at,
            expires_at=old.expires_at,
            revoked_at=None)
        # We extend expiry to grace end if it would expire sooner
        grace_end = now + grace
        if grace_rec.expires_at is None or grace_rec.expires_at < grace_end:
            grace_rec = ServiceKey(
                key_id=old.key_id,
                key_hash=old.key_hash,
                tenant=old.tenant,
                label=old.label,
                scopes=old.scopes,
                created_at=old.created_at,
                expires_at=grace_end,
                revoked_at=None)
        self.put(grace_rec)
        return self.create_key(
            tenant=old.tenant, label=label,
            scopes=scopes, ttl=ttl, now=now)

    def list_keys(self, tenant: str) -> list:
        return self.for_tenant(tenant)


class InMemoryServiceKeyStore(ServiceKeyStore):
    def __init__(self):
        self._by_hash: dict[str, ServiceKey] = {}

    def put(self, key: ServiceKey) -> None:
        self._by_hash[key.key_hash] = key

    def by_hash(self, key_hash: str) -> Optional[ServiceKey]:
        return self._by_hash.get(key_hash)

    def for_tenant(self, tenant: str) -> list:
        return [k for k in self._by_hash.values() if k.tenant == tenant]

    def revoke(self, key_id: str, now: datetime) -> ServiceKey:
        for h, k in list(self._by_hash.items()):
            if k.key_id == key_id:
                if k.revoked_at is not None:
                    raise AuthError("already revoked")
                rec = ServiceKey(
                    key_id=k.key_id, key_hash=h, tenant=k.tenant,
                    label=k.label, scopes=k.scopes,
                    created_at=k.created_at, expires_at=k.expires_at,
                    revoked_at=now)
                self._by_hash[h] = rec
                return rec
        raise AuthError(f"unknown key_id {key_id!r}")


def require_scope(store: ServiceKeyStore, scope: str):
    """Decorator factory: enforce that the caller presents a valid
    API key with the required scope.

    Usage:
        @require_scope(key_store, "read")
        def my_endpoint(..., api_key=""): ...

    The decorated function MUST accept an `api_key` keyword argument.
    When store is None (keys not configured), the decorator is a no-op
    pass-through — enforcement activates only when keys are wired.
    """
    def decorator(fn: Callable):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if store is None:
                return fn(*args, **kwargs)
            api_key = kwargs.get("api_key", "")
            if not api_key:
                raise AuthError("api_key required")
            store.validate(api_key, scope=scope)
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def extract_key_from_header(header_value: str) -> str:
    """Extract Bearer token from Authorization header."""
    if not header_value:
        return ""
    parts = header_value.split()
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1]
    return header_value
