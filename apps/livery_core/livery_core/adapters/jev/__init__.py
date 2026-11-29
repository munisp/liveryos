"""Jev decision layer (typesafe.ai) — advisory routing for LiveryOS.

Jev answers Choice/Score/Noul questions with calibrated probabilities in
~200 ms. We use it where fast, repeatable semantic decisions unblock
automation; deterministic logic (money, dates, policy rules) stays in code.

Honesty rules:
- No credentials/transport → NotConfiguredError; callers fall back to
  rule-based logic labeled engine "fallback-rules". Decisions are never faked.
- PII fencing: personal-data keys are rejected before any wire call.
- Advisory only: thresholds are tenant-tunable and safety flags always win.
"""

from .client import (
    Decision,
    JevClient,
    JevError,
    JevTimeout,
    NotConfiguredError,
    PIIFenceError,
    check_state,
)
from .triage import (
    INTENTS,
    COMPLEXITY_LEVELS,
    RoutingThresholds,
    TriageResult,
    fallback_triage,
    triage_request,
)
from .guardrail import (
    HANDOFF_THRESHOLD,
    INTENT_MIN_CONFIDENCE,
    GuardrailVerdict,
    check_spoken_response,
)
from .intake import (
    ConciergeIntake,
    request_triaged,
    voice_response_gated,
)
from .calibrate import (
    MIN_SAMPLES_FOR_SUGGESTION,
    TARGET_AUTO_QUOTE_SUCCESS,
    CalibrationBucket,
    CalibrationReport,
    RecordedDecision,
    calibrate,
    records_from_rows,
    render_report,
)

from .decision_log import (
    UNLABELED,
    CALIBRATION_SQL,
    DecisionLogError,
    DecisionLogWriter,
    InMemoryDecisionLog,
    LabelConflictError,
    insert_params,
    label_params,
)

__all__ = [
    "Decision", "JevClient", "JevError", "JevTimeout", "NotConfiguredError",
    "PIIFenceError", "check_state",
    "INTENTS", "COMPLEXITY_LEVELS", "RoutingThresholds", "TriageResult",
    "fallback_triage", "triage_request",
    "HANDOFF_THRESHOLD", "INTENT_MIN_CONFIDENCE", "GuardrailVerdict",
    "check_spoken_response",
    "ConciergeIntake", "request_triaged", "voice_response_gated",
    "MIN_SAMPLES_FOR_SUGGESTION", "TARGET_AUTO_QUOTE_SUCCESS",
    "CalibrationBucket", "CalibrationReport", "RecordedDecision", "calibrate",
    "records_from_rows", "render_report",
    "UNLABELED", "CALIBRATION_SQL", "DecisionLogError", "DecisionLogWriter",
    "InMemoryDecisionLog", "LabelConflictError", "insert_params", "label_params",
]
