"""Tenant onboarding — end-to-end, resumable, compensating.

Replaces the shell-script-only flow (which had an unfinished keycloak step for
the Keycloak realm and no stakeholder/API-key provisioning at all) with an
explicit state machine:

  registry -> site_provision -> market_defaults -> admin_user
  -> keycloak_realm -> payment_rails -> telephony_pool -> widget_keys
  -> kyc_profile -> go_live

Honesty rules (same platform discipline):
- Every step is idempotent and resumable — a failed run resumes at the
  failed step, never re-runs completed side effects blindly.
- Steps declare COMPENSATIONS; a terminal failure rolls back in reverse
  order. Rollback failure is surfaced, never swallowed.
- go_live is GATED on preflight checks (payment rails, auth, BI, telephony,
  Jev). A tenant never goes live with unverified integrations.
- Executors are injectable: production wires bench/kcctl/HTTP; tests wire
  fakes. The workflow never fabricates success — a step without an executor
  raises NotWiredError instead of pretending.
"""

from .workflow import (
    ONBOARDING_STEPS,
    NotWiredError,
    OnboardingError,
    OnboardingWorkflow,
    StepExecutor,
    StepStatus,
    WorkflowStatus,
)
from .stakeholders import (
    ROLE_PERMISSIONS,
    Stakeholder,
    StakeholderError,
    StakeholderRegistry,
    StakeholderStatus,
)
from .apikeys import (
    ApiKey,
    ApiKeyError,
    ApiKeyStore,
    InMemoryApiKeyStore,
    SDKConfig,
    issue_key,
    sdk_config,
)
from .preflight import (
    CheckResult,
    PreflightReport,
    run_preflight,
)

__all__ = [
    "ONBOARDING_STEPS", "NotWiredError", "OnboardingError",
    "OnboardingWorkflow", "StepExecutor", "StepStatus", "WorkflowStatus",
    "ROLE_PERMISSIONS", "Stakeholder", "StakeholderError",
    "StakeholderRegistry", "StakeholderStatus",
    "ApiKey", "ApiKeyError", "ApiKeyStore", "InMemoryApiKeyStore",
    "SDKConfig", "issue_key", "sdk_config",
    "CheckResult", "PreflightReport", "run_preflight",
]
