"""Bridge-level rate limiting — per-tenant + per-key token bucket.

Mirrors CE semantics with explicit rate classes (read / write / webhook).
Honest 429-shaped refusals carry retry_after.  The decorator is default-off
like require_scope; enforcement activates only when a limiter is wired.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import wraps
from typing import Callable, Optional

from ..scale.ratelimit import RateDecision, RateLimitError, TierLimits, TokenBucket


class BridgeRateLimitError(RuntimeError):
    pass


class RateLimitRefused(BridgeRateLimitError):
    """Honest 429-shaped refusal."""

    def __init__(self, retry_after: float, key: str):
        self.retry_after = retry_after
        self.key = key
        super().__init__(f"rate limit exceeded for {key}; retry_after={retry_after:.2f}s")


@dataclass(frozen=True)
class RateClass:
    """Named rate class with TierLimits."""
    name: str
    limits: TierLimits


READ = RateClass("read", TierLimits(rate_per_sec=50.0, burst=80))
WRITE = RateClass("write", TierLimits(rate_per_sec=10.0, burst=20))
WEBHOOK = RateClass("webhook", TierLimits(rate_per_sec=20.0, burst=40))


class Limiter:
    """Per-tenant + per-key token bucket with injectable clock."""

    def __init__(
        self,
        *,
        clock: Optional[Callable[[], float]] = None,
    ):
        self._clock = clock or (lambda: __import__("time").monotonic())
        self._buckets: dict[str, TokenBucket] = {}
        self._lock = __import__("threading").Lock()

    def _bucket(self, rate_class: RateClass) -> TokenBucket:
        with self._lock:
            b = self._buckets.get(rate_class.name)
            if b is None:
                b = TokenBucket(rate_class.limits)
                self._buckets[rate_class.name] = b
            return b

    def check(
        self,
        tenant: str,
        key: str,
        rate_class: RateClass,
        cost: float = 1.0,
    ) -> RateDecision:
        """Check a (tenant, key) against a rate class.  Returns decision or
        raises RateLimitRefused with retry_after."""
        bucket_key = f"{tenant}:{key}:{rate_class.name}"
        bucket = self._bucket(rate_class)
        decision = bucket.check(bucket_key, self._clock(), cost=cost)
        if not decision.allowed:
            raise RateLimitRefused(decision.retry_after, bucket_key)
        return decision

    def reset(self, tenant: str, key: str, rate_class: RateClass) -> None:
        bucket_key = f"{tenant}:{key}:{rate_class.name}"
        self._bucket(rate_class).reset(bucket_key)


def require_rate_limit(
    limiter: Optional[Limiter],
    rate_class: RateClass,
    *,
    tenant_key: str = "tenant",
    api_key: str = "api_key",
):
    """Decorator factory: enforce rate limiting per (tenant, api_key).

    Usage:
        @require_rate_limit(limiter, READ)
        def my_endpoint(..., tenant="", api_key=""): ...

    When limiter is None (not configured), the decorator is a no-op
    pass-through — enforcement activates only when wired.
    """
    def decorator(fn: Callable):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if limiter is None:
                return fn(*args, **kwargs)
            tenant = kwargs.get(tenant_key, "")
            key = kwargs.get(api_key, "")
            if not tenant:
                raise BridgeRateLimitError("tenant required for rate limiting")
            if not key:
                raise BridgeRateLimitError("api_key required for rate limiting")
            limiter.check(tenant, key, rate_class)
            return fn(*args, **kwargs)
        return wrapper
    return decorator
