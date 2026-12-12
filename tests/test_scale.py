"""Scale tests — rate limiting, autoscaling policy, security headers."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.scale import (  # noqa: E402
    AutoscalePolicy, Metrics, RateLimitError, SecurityHeaders,
    TierLimits, TokenBucket, TIER_LIMITS, CorsPolicy,
)


# ---------------- rate limiting ----------------

def test_tier_limits_refuse_unlimited():
    with pytest.raises(RateLimitError, match="positive"):
        TierLimits(rate_per_sec=0.0, burst=10)
    with pytest.raises(RateLimitError, match="positive"):
        TierLimits(rate_per_sec=10.0, burst=0)


def test_bucket_allows_burst_then_throttles():
    b = TokenBucket(TierLimits(rate_per_sec=10.0, burst=5))
    for _ in range(5):
        assert b.check("t1:k1", now=1000.0).allowed
    d = b.check("t1:k1", now=1000.0)
    assert not d.allowed
    assert d.retry_after == pytest.approx(0.1)   # 1 token at 10/s


def test_bucket_refills_over_time():
    b = TokenBucket(TierLimits(rate_per_sec=10.0, burst=5))
    for _ in range(5):
        b.check("t1:k1", now=0.0)
    d = b.check("t1:k1", now=0.5)                # +5 tokens elapsed
    assert d.allowed


def test_bucket_isolates_keys_noisy_neighbor():
    b = TokenBucket(TierLimits(rate_per_sec=1.0, burst=2))
    b.check("abusive", now=0.0)
    b.check("abusive", now=0.0)
    assert not b.check("abusive", now=0.0).allowed
    assert b.check("honest", now=0.0).allowed    # unaffected


def test_bucket_requires_key_and_positive_cost():
    b = TokenBucket(TIER_LIMITS["default"])
    with pytest.raises(RateLimitError, match="key required"):
        b.check("", now=0.0)
    with pytest.raises(RateLimitError, match="positive"):
        b.check("k", now=0.0, cost=0.0)


def test_telemetry_tier_is_hottest():
    assert TIER_LIMITS["telemetry"].rate_per_sec > \
        TIER_LIMITS["partner"].rate_per_sec > \
        TIER_LIMITS["onboarding"].rate_per_sec


# ---------------- autoscaling ----------------

def m(queue=0, cpu=0.5, p95=100.0, replicas=3, now=1000.0):
    return Metrics(queue_depth=queue, cpu_utilization=cpu,
                   p95_latency_ms=p95, current_replicas=replicas, now=now)


def test_autoscale_holds_within_bands():
    p = AutoscalePolicy(floor=3, ceiling=60)
    d = p.decide(m(queue=100))
    assert d.direction == "hold" and d.replicas == 3


def test_autoscale_scales_up_on_queue_backlog():
    p = AutoscalePolicy(floor=3, ceiling=60)
    d = p.decide(m(queue=600, replicas=3))       # 600/50 = 12 desired
    assert d.direction == "up" and d.replicas == 12
    assert "queue=600" in d.reason


def test_autoscale_ceiling_is_cost_guardrail():
    p = AutoscalePolicy(floor=3, ceiling=10)
    d = p.decide(m(queue=100_000, replicas=8))
    assert d.replicas == 10                      # clamped, not bankrupt


def test_autoscale_floor_is_latency_guardrail():
    with pytest.raises(ValueError, match="floor"):
        AutoscalePolicy(floor=0, ceiling=10)
    p = AutoscalePolicy(floor=2, ceiling=10)
    assert p.desired_replicas(m(queue=0, replicas=5)) >= 2


def test_autoscale_up_cooldown_short_down_cooldown_long():
    p = AutoscalePolicy(floor=2, ceiling=60)
    d1 = p.decide(m(queue=500, replicas=3, now=1000.0))
    assert d1.direction == "up"
    d2 = p.decide(m(queue=600, replicas=d1.replicas, now=1030.0))
    assert d2.direction == "hold"                # 30s < 60s up-cooldown
    # Scale down: last change at 1000, down-cooldown 300s
    d3 = p.decide(m(queue=0, replicas=d1.replicas, now=1100.0))
    assert d3.direction == "hold" and "cooldown" in d3.reason
    d4 = p.decide(m(queue=0, replicas=d1.replicas, now=1400.0))
    assert d4.direction == "down"


def test_autoscale_downscales_one_step_at_a_time():
    p = AutoscalePolicy(floor=2, ceiling=60)
    p.decide(m(queue=500, replicas=3, now=0.0))   # jump up
    d = p.decide(m(queue=0, replicas=10, now=1000.0))
    assert d.replicas == 9                        # one step, never a cliff


def test_autoscale_cpu_and_latency_signals():
    p = AutoscalePolicy(floor=3, ceiling=60)
    assert p.desired_replicas(m(cpu=0.9, replicas=3)) == 4
    assert p.desired_replicas(m(p95=1500.0, replicas=3)) == 4


# ---------------- security headers / CORS ----------------

def test_security_headers_baseline_complete():
    h = dict(SecurityHeaders.baseline().headers)
    assert h["Strict-Transport-Security"].startswith("max-age=63072000")
    assert h["X-Content-Type-Options"] == "nosniff"
    assert h["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in h["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in h["Content-Security-Policy"]


def test_widget_frame_ancestors_https_only():
    w = dict(SecurityHeaders.widget("https://acme.example").headers)
    assert "frame-ancestors https://acme.example" in \
        w["Content-Security-Policy"]
    assert w["X-Frame-Options"] == "SAMEORIGIN"
    with pytest.raises(ValueError, match="https"):
        SecurityHeaders.widget("http://acme.example")


def test_cors_refuses_wildcard_and_http():
    with pytest.raises(ValueError, match="wildcard"):
        CorsPolicy(allowed_origins=frozenset({"*"}))
    with pytest.raises(ValueError, match="https"):
        CorsPolicy(allowed_origins=frozenset({"http://x.example"}))


def test_cors_echoes_only_allowed_origin():
    c = CorsPolicy(allowed_origins=frozenset({"https://acme.example"}))
    assert c.response_headers("https://evil.example") == {}
    h = c.response_headers("https://acme.example")
    assert h["Access-Control-Allow-Origin"] == "https://acme.example"
    assert h["Access-Control-Allow-Credentials"] == "true"
    assert h["Vary"] == "Origin"


# ---------------- bridge rate limiting ----------------

def test_bridge_bucket_math_and_refill():
    from livery_core.bridge.ratelimit import Limiter, READ
    clock = [0.0]
    lim = Limiter(clock=lambda: clock[0])
    # burst of 80
    for _ in range(80):
        lim.check("t1", "k1", READ)
    with pytest.raises(Exception, match="rate limit exceeded"):
        lim.check("t1", "k1", READ)
    # refill at 50/s for 1 second -> +50 tokens
    clock[0] += 1.0
    lim.check("t1", "k1", READ)


def test_bridge_tenant_isolation():
    from livery_core.bridge.ratelimit import Limiter, READ
    clock = [0.0]
    lim = Limiter(clock=lambda: clock[0])
    # exhaust tenant-a
    for _ in range(80):
        lim.check("tenant-a", "k1", READ)
    with pytest.raises(Exception, match="rate limit exceeded"):
        lim.check("tenant-a", "k1", READ)
    # tenant-b unaffected
    lim.check("tenant-b", "k1", READ)


def test_bridge_429_shape_has_retry_after():
    from livery_core.bridge.ratelimit import Limiter, READ, RateLimitRefused
    clock = [0.0]
    lim = Limiter(clock=lambda: clock[0])
    for _ in range(80):
        lim.check("t1", "k1", READ)
    with pytest.raises(RateLimitRefused) as exc:
        lim.check("t1", "k1", READ)
    assert exc.value.retry_after > 0
    assert "t1:k1:read" in exc.value.key


def test_bridge_decorator_no_op_when_none():
    from livery_core.bridge.ratelimit import require_rate_limit, READ

    @require_rate_limit(None, READ)
    def endpoint(tenant="", api_key=""):
        return "ok"

    assert endpoint(tenant="t1", api_key="k1") == "ok"


def test_bridge_decorator_enforces_when_wired():
    from livery_core.bridge.ratelimit import Limiter, READ, require_rate_limit
    clock = [0.0]
    lim = Limiter(clock=lambda: clock[0])

    @require_rate_limit(lim, READ)
    def endpoint(tenant="", api_key=""):
        return "ok"

    for _ in range(80):
        assert endpoint(tenant="t1", api_key="k1") == "ok"
    with pytest.raises(Exception, match="rate limit exceeded"):
        endpoint(tenant="t1", api_key="k1")


def test_bridge_decorator_requires_tenant_and_key():
    from livery_core.bridge.ratelimit import Limiter, READ, require_rate_limit, BridgeRateLimitError
    lim = Limiter()

    @require_rate_limit(lim, READ)
    def endpoint(tenant="", api_key=""):
        return "ok"

    with pytest.raises(BridgeRateLimitError, match="tenant required"):
        endpoint()
    with pytest.raises(BridgeRateLimitError, match="api_key required"):
        endpoint(tenant="t1")
