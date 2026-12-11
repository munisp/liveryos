"""Autoscaling policy engine — deterministic metrics -> replicas.

KEDA/HPA execute the scaling in Kubernetes; THIS module is the policy
brain and it is deliberately deterministic and testable: given the same
metrics it always returns the same decision, and every decision carries
the reason an operator can audit after an incident.

Rules that keep money safe:
- Scale UP fast (surge events — a Grand Prix weekend is the business
  case), scale DOWN slow (a premature scale-down during a payment
  capture spike drops in-flight sagas).
- Cooldowns are asymmetric: up-cooldown short, down-cooldown long.
- Replicas are bounded [floor, ceiling] — the ceiling is a cost
  guardrail, the floor is a latency guardrail.
- Queue-depth is the primary signal for workers (saga backlog is the
  earliest warning of funds-flow trouble), CPU is secondary.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Metrics:
    queue_depth: int              # pending saga/work items
    cpu_utilization: float        # 0.0 - 1.0
    p95_latency_ms: float
    current_replicas: int
    now: float                    # monotonic seconds (injected)


@dataclass(frozen=True)
class AutoscaleDecision:
    replicas: int
    direction: str                # "up" | "down" | "hold"
    reason: str


class AutoscalePolicy:
    def __init__(self, *, floor: int, ceiling: int,
                 target_queue_per_replica: int = 50,
                 cpu_scale_up: float = 0.75, cpu_scale_down: float = 0.25,
                 latency_scale_up_ms: float = 800.0,
                 up_cooldown_s: float = 60.0,
                 down_cooldown_s: float = 300.0):
        if floor < 1:
            raise ValueError("floor must be >= 1 — zero replicas is an outage")
        if ceiling < floor:
            raise ValueError("ceiling must be >= floor")
        self.floor = floor
        self.ceiling = ceiling
        self.target_q = target_queue_per_replica
        self.cpu_up = cpu_scale_up
        self.cpu_down = cpu_scale_down
        self.lat_up = latency_scale_up_ms
        self.up_cd = up_cooldown_s
        self.down_cd = down_cooldown_s
        self._last_change_at: float = float("-inf")
        self._last_direction: str = "hold"

    def desired_replicas(self, m: Metrics) -> int:
        """Pure function of metrics — no cooldowns, fully deterministic."""
        by_queue = -(-m.queue_depth // self.target_q)     # ceil division
        by_cpu = self._cpu_demand(m)
        by_latency = (m.current_replicas + 1
                      if m.p95_latency_ms > self.lat_up else 0)
        desired = max(self.floor, by_queue, by_cpu, by_latency,
                      min(m.current_replicas, self.floor))
        return max(self.floor, min(self.ceiling, desired))

    def decide(self, m: Metrics) -> AutoscaleDecision:
        desired = self.desired_replicas(m)
        current = m.current_replicas
        if desired == current:
            return AutoscaleDecision(current, "hold",
                                     "within target bands")
        direction = "up" if desired > current else "down"
        cooldown = self.up_cd if direction == "up" else self.down_cd
        if m.now - self._last_change_at < cooldown:
            return AutoscaleDecision(
                current, "hold",
                f"{direction} suppressed by {cooldown:.0f}s cooldown "
                f"(last change {m.now - self._last_change_at:.0f}s ago)")
        # Downscale one step at a time; upscale can jump to demand.
        replicas = (desired if direction == "up"
                    else max(desired, current - 1))
        self._last_change_at = m.now
        self._last_direction = direction
        return AutoscaleDecision(
            replicas, direction,
            f"queue={m.queue_depth} cpu={m.cpu_utilization:.2f} "
            f"p95={m.p95_latency_ms:.0f}ms -> {replicas}")

    def _cpu_demand(self, m: Metrics) -> int:
        if m.cpu_utilization > self.cpu_up:
            return m.current_replicas + 1
        return 0
