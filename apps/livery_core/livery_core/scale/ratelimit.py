"""Token-bucket rate limiting — per API key, per tenant, per tier.

Whole-country scale means hostile traffic is a certainty, not a risk:
credential stuffing against onboarding, quote-scraping against the
pricing API, widget abuse from a single tenant. A deterministic token
bucket is auditable (an operator can recompute any decision by hand)
and cheap enough to run at the edge of every service.

Design rules:
- Limits are per (bucket_key) — typically f"{tenant}:{api_key}" — so one
  abusive tenant cannot starve the platform (no noisy-neighbor effect).
- Burst is explicit and finite; sustained rate is the refill rate.
- Denials carry retry_after so honest clients back off instead of
  hammering.
- Fail CLOSED on misconfiguration (non-positive limits raise) — a
  silently unlimited bucket is a vulnerability, not a feature.
"""

from __future__ import annotations

from dataclasses import dataclass


class RateLimitError(RuntimeError):
    pass


@dataclass(frozen=True)
class TierLimits:
    """Sustained requests/second and burst size for a client tier."""
    rate_per_sec: float
    burst: int

    def __post_init__(self):
        if self.rate_per_sec <= 0:
            raise RateLimitError("rate_per_sec must be positive — "
                                 "an unlimited tier is not a tier")
        if self.burst <= 0:
            raise RateLimitError("burst must be positive")


TIER_LIMITS = {
    # Onboarding/KYC endpoints: document uploads are expensive (OCR+VLM).
    "onboarding": TierLimits(rate_per_sec=2.0, burst=5),
    # Partner farm-in (concierge-engine): quotes + bookings.
    "partner": TierLimits(rate_per_sec=50.0, burst=100),
    # Booking widget on tenant sites: high volume, per-widget-key.
    "widget": TierLimits(rate_per_sec=20.0, burst=40),
    # Driver position reports: the hottest path in the system.
    "telemetry": TierLimits(rate_per_sec=200.0, burst=400),
    # Everything else / default.
    "default": TierLimits(rate_per_sec=10.0, burst=20),
}


@dataclass(frozen=True)
class RateDecision:
    allowed: bool
    remaining: float
    retry_after: float            # seconds; 0.0 when allowed


class TokenBucket:
    """Classic token bucket with explicit time injection (no wall clock).

    The caller supplies `now` (monotonic seconds). Deterministic in
    tests, honest in production — a limiter that secretly reads the
    wall clock cannot be audited or replayed.
    """

    def __init__(self, limits: TierLimits):
        self._limits = limits
        self._tokens: dict = {}     # key -> (tokens, last_refill)

    def check(self, key: str, now: float, cost: float = 1.0) -> RateDecision:
        if cost <= 0:
            raise RateLimitError("cost must be positive")
        if not key:
            raise RateLimitError("bucket key required — anonymous "
                                 "traffic must be keyed at the edge first")
        tokens, last = self._tokens.get(key, (float(self._limits.burst), now))
        elapsed = max(0.0, now - last)
        tokens = min(float(self._limits.burst),
                     tokens + elapsed * self._limits.rate_per_sec)
        if tokens >= cost:
            self._tokens[key] = (tokens - cost, now)
            return RateDecision(True, tokens - cost, 0.0)
        deficit = cost - tokens
        self._tokens[key] = (tokens, now)   # state advances; no free retry
        return RateDecision(False, tokens, deficit / self._limits.rate_per_sec)

    def reset(self, key: str) -> None:
        """Administrative reset (e.g. after a false-positive block)."""
        self._tokens.pop(key, None)
