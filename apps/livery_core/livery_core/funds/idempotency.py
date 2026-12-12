"""Idempotency — exactly-once semantics for every money command.

Production backing: Redis `SET key token NX PX ttl` — the atomic
test-and-set that makes concurrent duplicate commands safe. This module
is the deterministic contract; the store is injected (Redis in prod,
in-memory in tests).

States: PROCESSING (claimed, not finished — a concurrent duplicate gets
a conflict, not a double charge) -> COMPLETED (result replayed) or
FAILED (may retry after TTL).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional


class IdempotencyError(RuntimeError):
    pass


PROCESSING = "processing"
COMPLETED = "completed"
FAILED = "failed"

DEFAULT_TTL_S = 24 * 3600        # a day: covers PSP webhook retries


@dataclass(frozen=True)
class Claim:
    key: str
    state: str                    # PROCESSING | COMPLETED | FAILED
    result: Optional[dict]        # replayed result when COMPLETED
    acquired: bool                # True = caller owns execution


class InMemoryIdemStore:
    """Mirrors Redis SET-NX-PX semantics for tests."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._data: dict = {}
        self._clock = clock
        self._lock = threading.Lock()

    def set_nx(self, key: str, value: tuple, ttl_s: int) -> bool:
        now = self._clock()
        with self._lock:
            entry = self._data.get(key)
            if entry is not None:
                _, expires_at = entry
                if expires_at > now:
                    return False
            self._data[key] = (value, now + ttl_s)
            return True

    def get(self, key: str) -> Optional[tuple]:
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            value, expires_at = entry
            if expires_at <= self._clock():
                del self._data[key]
                return None
            return value

    def put(self, key: str, value: tuple, ttl_s: int) -> None:
        with self._lock:
            self._data[key] = (value, self._clock() + ttl_s)


class IdempotencyGuard:
    """Claim -> execute -> record. Duplicate completed commands replay
    the stored result; duplicate in-flight commands raise a conflict
    instead of double-charging."""

    def __init__(self, store: InMemoryIdemStore,
                 ttl_s: int = DEFAULT_TTL_S):
        if ttl_s <= 0:
            raise IdempotencyError("TTL must be positive — an eternal "
                                   "idempotency key is a memory leak, "
                                   "a zero TTL is no idempotency")
        self._store = store
        self._ttl = ttl_s

    def claim(self, key: str) -> Claim:
        if not key:
            raise IdempotencyError("idempotency key required for any "
                                   "command that moves money")
        existing = self._store.get(key)
        if existing is not None:
            state, result = existing
            if state == COMPLETED:
                return Claim(key, COMPLETED, result, acquired=False)
            if state == PROCESSING:
                return Claim(key, PROCESSING, None, acquired=False)
            # FAILED within TTL: explicit failure is retryable — reclaim
            # the key for a fresh attempt.
            self._store.put(key, (PROCESSING, None), self._ttl)
            return Claim(key, PROCESSING, None, acquired=True)
        acquired = self._store.set_nx(key, (PROCESSING, None), self._ttl)
        if not acquired:
            return Claim(key, PROCESSING, None, acquired=False)
        return Claim(key, PROCESSING, None, acquired=True)

    def complete(self, key: str, result: dict) -> None:
        self._store.put(key, (COMPLETED, result), self._ttl)

    def fail(self, key: str) -> None:
        self._store.put(key, (FAILED, None), self._ttl)
