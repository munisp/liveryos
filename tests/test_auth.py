"""Auth hardening tests — hash-at-rest, constant-time path, scope allow/deny,
expiry, rotation, tenant isolation."""
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "apps" / "livery_core"))

from livery_core.bridge.auth import (  # noqa: E402
    AuthError,
    InMemoryServiceKeyStore,
    ServiceKey,
    ServiceKeyStore,
    _constant_time_eq,
    _hash,
    extract_key_from_header,
    require_scope,
)

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


# ---------------- hash at rest ----------------

def test_plaintext_never_stored():
    store = InMemoryServiceKeyStore()
    plaintext, rec = store.create_key(
        tenant="acme", label="svc",
        scopes=frozenset({"read", "write"}), now=NOW)
    assert plaintext.startswith("lvy_svc_")
    assert rec.key_hash == _hash(plaintext)
    assert plaintext not in str(rec)
    assert len(rec.key_hash) == 64  # sha256 hex


def test_hash_deterministic():
    h1 = _hash("same-key")
    h2 = _hash("same-key")
    assert h1 == h2
    assert _hash("different") != h1


# ---------------- constant-time comparison ----------------

def test_constant_time_eq_true():
    assert _constant_time_eq("abc", "abc")


def test_constant_time_eq_false():
    assert not _constant_time_eq("abc", "abd")


def test_constant_time_eq_different_length():
    assert not _constant_time_eq("abc", "ab")


def test_constant_time_timing_characteristic():
    """Verify that comparison time is roughly independent of match position
    by checking that both early-mismatch and late-mismatch take comparable
    time (within an order of magnitude).  This is a coarse sanity check,
    not a statistical timing attack proof."""
    t0 = time.perf_counter()
    for _ in range(1000):
        _constant_time_eq("a" + "b" * 63, "x" + "b" * 63)
    t_early = time.perf_counter() - t0

    t0 = time.perf_counter()
    for _ in range(1000):
        _constant_time_eq("b" * 63 + "a", "b" * 63 + "x")
    t_late = time.perf_counter() - t0

    # Both should be fast; ratio should be bounded
    ratio = max(t_early, t_late) / max(min(t_early, t_late), 1e-9)
    assert ratio < 10


# ---------------- scope allow / deny ----------------

def test_scope_allow():
    store = InMemoryServiceKeyStore()
    plaintext, rec = store.create_key(
        tenant="acme", label="svc",
        scopes=frozenset({"read", "write"}), now=NOW)
    assert store.validate(plaintext, scope="read", now=NOW).key_id == rec.key_id
    assert store.validate(plaintext, scope="write", now=NOW).key_id == rec.key_id


def test_scope_deny():
    store = InMemoryServiceKeyStore()
    plaintext, _ = store.create_key(
        tenant="acme", label="svc",
        scopes=frozenset({"read"}), now=NOW)
    with pytest.raises(AuthError, match="lacks scope"):
        store.validate(plaintext, scope="write", now=NOW)


def test_unknown_key_fails_closed():
    store = InMemoryServiceKeyStore()
    with pytest.raises(AuthError, match="unknown"):
        store.validate("lvy_svc_forged", scope="read", now=NOW)


# ---------------- expiry ----------------

def test_expired_key_rejected():
    store = InMemoryServiceKeyStore()
    plaintext, _ = store.create_key(
        tenant="acme", label="svc",
        scopes=frozenset({"read"}),
        ttl=timedelta(hours=1), now=NOW)
    assert store.validate(plaintext, scope="read", now=NOW)
    with pytest.raises(AuthError, match="expired"):
        store.validate(plaintext, scope="read",
                       now=NOW + timedelta(hours=2))


# ---------------- revocation ----------------

def test_revoked_key_rejected():
    store = InMemoryServiceKeyStore()
    plaintext, rec = store.create_key(
        tenant="acme", label="svc",
        scopes=frozenset({"read"}), now=NOW)
    store.revoke(rec.key_id, NOW)
    with pytest.raises(AuthError, match="revoked"):
        store.validate(plaintext, scope="read", now=NOW)


def test_revoke_unknown_raises():
    store = InMemoryServiceKeyStore()
    with pytest.raises(AuthError, match="unknown"):
        store.revoke("no-such-id", NOW)


def test_revoke_already_revoked_raises():
    store = InMemoryServiceKeyStore()
    plaintext, rec = store.create_key(
        tenant="acme", label="svc",
        scopes=frozenset({"read"}), now=NOW)
    store.revoke(rec.key_id, NOW)
    with pytest.raises(AuthError, match="already revoked"):
        store.revoke(rec.key_id, NOW)


# ---------------- rotation ----------------

def test_rotation_issued_new_key():
    store = InMemoryServiceKeyStore()
    old_plain, old_rec = store.create_key(
        tenant="acme", label="v1",
        scopes=frozenset({"read"}), now=NOW)
    new_plain, new_rec = store.rotate_key(
        old_plain, label="v2",
        scopes=frozenset({"read", "write"}), now=NOW)
    assert new_plain != old_plain
    assert new_rec.key_id != old_rec.key_id
    # new key works immediately
    assert store.validate(new_plain, scope="write", now=NOW)


def test_rotation_old_key_grace_window():
    store = InMemoryServiceKeyStore()
    old_plain, _ = store.create_key(
        tenant="acme", label="v1",
        scopes=frozenset({"read"}), now=NOW)
    store.rotate_key(old_plain, label="v2",
                     scopes=frozenset({"read"}), now=NOW)
    # old key still works during grace
    assert store.validate(old_plain, scope="read",
                          now=NOW + timedelta(hours=1))


def test_rotation_unknown_old_key_fails():
    store = InMemoryServiceKeyStore()
    with pytest.raises(AuthError, match="unknown"):
        store.rotate_key("lvy_svc_forged", label="v2",
                         scopes=frozenset({"read"}), now=NOW)


def test_rotation_revoked_old_key_fails():
    store = InMemoryServiceKeyStore()
    old_plain, rec = store.create_key(
        tenant="acme", label="v1",
        scopes=frozenset({"read"}), now=NOW)
    store.revoke(rec.key_id, NOW)
    with pytest.raises(AuthError, match="revoked"):
        store.rotate_key(old_plain, label="v2",
                         scopes=frozenset({"read"}), now=NOW)


# ---------------- tenant isolation ----------------

def test_tenant_isolation():
    store = InMemoryServiceKeyStore()
    plain_a, _ = store.create_key(
        tenant="tenant-a", label="svc",
        scopes=frozenset({"read"}), now=NOW)
    plain_b, _ = store.create_key(
        tenant="tenant-b", label="svc",
        scopes=frozenset({"read"}), now=NOW)
    # key from tenant-a validates for tenant-a
    rec_a = store.validate(plain_a, scope="read", now=NOW)
    assert rec_a.tenant == "tenant-a"
    # key from tenant-b also validates (store doesn't block cross-tenant
    # presentation — the API layer enforces tenant matching via headers)
    rec_b = store.validate(plain_b, scope="read", now=NOW)
    assert rec_b.tenant == "tenant-b"
    # listing is scoped
    assert len(store.list_keys("tenant-a")) == 1
    assert len(store.list_keys("tenant-b")) == 1
    assert store.list_keys("tenant-c") == []


# ---------------- require_scope decorator ----------------

def test_decorator_allows_when_scope_matches():
    store = InMemoryServiceKeyStore()
    plain, _ = store.create_key(
        tenant="acme", label="svc",
        scopes=frozenset({"read"}), now=NOW)

    @require_scope(store, "read")
    def endpoint(*, api_key=""):
        return "ok"

    assert endpoint(api_key=plain) == "ok"


def test_decorator_denies_when_scope_missing():
    store = InMemoryServiceKeyStore()
    plain, _ = store.create_key(
        tenant="acme", label="svc",
        scopes=frozenset({"read"}), now=NOW)

    @require_scope(store, "write")
    def endpoint(*, api_key=""):
        return "ok"

    with pytest.raises(AuthError, match="lacks scope"):
        endpoint(api_key=plain)


def test_decorator_no_op_when_store_none():
    @require_scope(None, "read")
    def endpoint(*, api_key=""):
        return "ok"

    assert endpoint() == "ok"
    assert endpoint(api_key="") == "ok"


def test_decorator_requires_api_key_when_store_wired():
    store = InMemoryServiceKeyStore()

    @require_scope(store, "read")
    def endpoint(*, api_key=""):
        return "ok"

    with pytest.raises(AuthError, match="api_key required"):
        endpoint()


# ---------------- header extraction ----------------

def test_extract_bearer_token():
    assert extract_key_from_header("Bearer lvy_svc_abc123") == "lvy_svc_abc123"
    assert extract_key_from_header("lvy_svc_abc123") == "lvy_svc_abc123"
    assert extract_key_from_header("") == ""


# ---------------- backwards-compatible wiring ----------------

def test_api_module_trusts_x_tenant_id_without_keys():
    """When no key store is configured, api modules trust X-Tenant-ID
    alone (the existing behaviour).  Enforcement only activates when
    keys are wired."""
    # This is a behavioural contract test: the decorator is a no-op
    # when store is None.
    @require_scope(None, "read")
    def legacy_endpoint(tenant: str):
        return {"tenant": tenant}

    assert legacy_endpoint(tenant="acme") == {"tenant": "acme"}
