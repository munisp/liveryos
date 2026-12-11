"""Onboarding workflow state machine — resumable, compensating, gated."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional

# Ordered steps. Each step MUST be idempotent: re-running a completed step
# is a no-op by contract of its executor.
ONBOARDING_STEPS = (
    "registry",          # tenant row in platform registry
    "site_provision",    # bench site + apps
    "market_defaults",   # currency/timezone/country
    "admin_user",        # tenant admin account
    "keycloak_realm",    # SSO realm (was a TODO placeholder in the shell flow)
    "payment_rails",     # Stripe/SEPA (or market rails) configured + verified
    "telephony_pool",    # masking numbers provisioned
    "widget_keys",       # booking-widget embed keys issued
    "kyc_profile",       # market KYC/KYB requirements configured
    "go_live",           # preflight-gated activation
)

# Steps whose failure is terminal for the run (rollback follows).
COMPENSABLE = {
    "registry": "unregister",
    "site_provision": "remove_site",
    "keycloak_realm": "delete_realm",
    "payment_rails": "disable_rails",
    "telephony_pool": "release_pool",
    "widget_keys": "revoke_keys",
}


class WorkflowStatus:
    PENDING = "pending"
    RUNNING = "running"
    FAILED = "failed"
    COMPENSATED = "compensated"
    LIVE = "live"


class StepStatus:
    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"


class OnboardingError(RuntimeError):
    """Step failed; run halted at the failed step with state preserved."""


class NotWiredError(OnboardingError):
    """Step has no executor. Refusing beats pretending it succeeded."""


@dataclass(frozen=True)
class StepExecutor:
    """do(ctx) performs the step; compensate(ctx) undoes it (may be None for
    non-compensable steps). Both must be idempotent."""
    do: Callable[[dict], None]
    compensate: Optional[Callable[[dict], None]] = None


@dataclass
class StepRecord:
    name: str
    status: str = StepStatus.PENDING
    detail: str = ""
    finished_at: Optional[datetime] = None


class OnboardingWorkflow:
    """Resumable onboarding run. State is kept explicitly so a crashed run
    can be resumed from the failed step — completed side effects are never
    blindly re-executed (idempotent executors make resume safe)."""

    def __init__(self, *, tenant: str, market: str,
                 executors: Optional[dict] = None):
        if not tenant:
            raise OnboardingError("tenant required")
        if market not in ("PT", "NG"):
            raise OnboardingError(f"market must be PT or NG, got {market!r}")
        self.tenant = tenant
        self.market = market
        self.status = WorkflowStatus.PENDING
        self.steps = {s: StepRecord(s) for s in ONBOARDING_STEPS}
        self._executors = executors or {}
        self.compensation_errors: "list[str]" = []

    def _ctx(self) -> dict:
        return {"tenant": self.tenant, "market": self.market,
                "currency": {"PT": "EUR", "NG": "NGN"}[self.market],
                "steps_done": [n for n, r in self.steps.items()
                               if r.status == StepStatus.DONE]}

    def run(self) -> str:
        """Run from the first non-done step. Returns final status."""
        if self.status == WorkflowStatus.LIVE:
            return self.status
        self.status = WorkflowStatus.RUNNING
        for name in ONBOARDING_STEPS:
            rec = self.steps[name]
            if rec.status == StepStatus.DONE:
                continue                      # resume: skip completed work
            ex = self._executors.get(name)
            if ex is None:
                rec.status = StepStatus.FAILED
                rec.detail = "no executor wired"
                self.status = WorkflowStatus.FAILED
                raise NotWiredError(
                    f"step {name!r} has no executor — refusing to fake it. "
                    f"Run is resumable from this step.")
            try:
                ex.do(self._ctx())
            except Exception as e:            # noqa: BLE001 — record + halt
                rec.status = StepStatus.FAILED
                rec.detail = str(e)
                self.status = WorkflowStatus.FAILED
                raise OnboardingError(
                    f"step {name!r} failed: {e}. Run is resumable.") from e
            rec.status = StepStatus.DONE
            rec.finished_at = datetime.now(timezone.utc)
        self.status = WorkflowStatus.LIVE
        return self.status

    def compensate(self) -> str:
        """Roll back completed compensable steps in reverse order.
        Compensation errors are COLLECTED and surfaced — never swallowed."""
        for name in reversed(ONBOARDING_STEPS):
            rec = self.steps[name]
            if rec.status != StepStatus.DONE or name not in COMPENSABLE:
                continue
            ex = self._executors.get(name)
            if ex is None or ex.compensate is None:
                self.compensation_errors.append(
                    f"{name}: no compensation wired ({COMPENSABLE[name]})")
                continue
            try:
                ex.compensate(self._ctx())
                rec.status = StepStatus.PENDING
            except Exception as e:            # noqa: BLE001 — collect
                self.compensation_errors.append(f"{name}: {e}")
        self.status = WorkflowStatus.COMPENSATED
        return self.status

    def resume(self) -> str:
        """Resume a failed run from the failed step."""
        if self.status not in (WorkflowStatus.FAILED, WorkflowStatus.RUNNING):
            raise OnboardingError(
                f"cannot resume from status {self.status!r}")
        failed = [n for n, r in self.steps.items()
                  if r.status == StepStatus.FAILED]
        for n in failed:                      # retry failed steps fresh
            self.steps[n].status = StepStatus.PENDING
        return self.run()
