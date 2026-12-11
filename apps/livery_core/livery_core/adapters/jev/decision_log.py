"""Decision-log writer — closes the calibration loop.

Triage decisions flow in as rows with intent_true = 'unlabeled'; a human
reviewer later attaches the truth label and outcome. Only LABELED rows feed
calibration — the 'unlabeled' sentinel is excluded from threshold math, so
pending reviews never poison a report.

Honesty rules (same platform discipline):
- Labels are written once. The LABEL SQL carries AND guards (intent_true
  still 'unlabeled', outcome_ok still NULL) — overwriting a reviewed label
  returns rowcount 0 and raises LabelConflictError. Silent label drift is
  how calibration becomes fiction.
- Fallback records keep confidence NULL (provenance), matching the schema.
- A store that isn't configured refuses (NotConfiguredError-style) rather
  than pretending rows were persisted.

Store pattern mirrors payments IntentStore: SQL builders are pure; an
injectable executor does I/O; InMemoryDecisionLog proves semantics in tests.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional

from .triage import INTENTS, TriageResult

UNLABELED = "unlabeled"

INSERT_SQL = (
    "INSERT INTO jev_decision_log "
    "(tenant, recorded_at, intent_true, intent_pred, confidence, complexity, "
    " action, outcome_ok) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
)
LABEL_SQL = (
    "UPDATE jev_decision_log SET intent_true = %s, outcome_ok = %s "
    "WHERE id = %s AND intent_true = '" + UNLABELED + "' AND outcome_ok IS NULL"
)
PENDING_SQL = (
    "SELECT id, recorded_at, intent_pred, confidence, complexity, action "
    "FROM jev_decision_log WHERE tenant = %s AND intent_true = '" + UNLABELED + "' "
    "ORDER BY recorded_at"
)
# NOTE: excludes unlabeled rows — only graded truth feeds calibration.
CALIBRATION_SQL = (
    "SELECT intent_true, intent_pred, confidence, complexity, action, outcome_ok "
    "FROM jev_decision_log WHERE tenant = %s AND intent_true <> '" + UNLABELED + "'"
)

Executor = Callable[[str, tuple], int]


class DecisionLogError(RuntimeError):
    """Store misconfigured or rejected a write."""


class LabelConflictError(DecisionLogError):
    """Row already labeled. Labels are write-once — never silently drift."""


def insert_params(tenant: str, result: TriageResult,
                  recorded_at: Optional[datetime] = None) -> tuple:
    """Pure builder: triage result -> INSERT params with the unlabeled
    sentinel. Fallback provenance survives as confidence=NULL."""
    if not tenant:
        raise DecisionLogError("tenant required — rows are tenant-scoped")
    confidence = None
    if result.decisions:
        confidence = result.decisions[0].confidence
    if result.engine not in ("jev", "fallback-rules"):
        raise DecisionLogError(f"unknown engine provenance {result.engine!r}")
    return (tenant, (recorded_at or datetime.now(timezone.utc)),
            UNLABELED, result.intent, confidence,
            result.complexity, result.action, None)


def label_params(row_id: int, intent_label: str,
                 outcome_ok: bool) -> tuple:
    """Pure builder: human label -> guarded UPDATE params."""
    if not isinstance(row_id, int) or row_id <= 0:
        raise DecisionLogError(f"bad row id {row_id!r}")
    if intent_label not in INTENTS:
        raise DecisionLogError(
            f"label {intent_label!r} not a known intent {sorted(INTENTS)} — "
            "labels must come from the same taxonomy as predictions.")
    return (intent_label, bool(outcome_ok), row_id)


class DecisionLogWriter:
    """Configured writer over an injectable executor."""

    def __init__(self, *, execute: Optional[Executor] = None):
        self._execute = execute

    def _require(self) -> Executor:
        if self._execute is None:
            raise DecisionLogError(
                "DecisionLogWriter needs an execute(sql, params) — refusing "
                "to pretend rows were persisted.")
        return self._execute

    def log_decision(self, tenant: str, result: TriageResult,
                     recorded_at: Optional[datetime] = None) -> None:
        self._require()(INSERT_SQL, insert_params(tenant, result, recorded_at))

    def label(self, row_id: int, intent_label: str, outcome_ok: bool) -> None:
        rows = self._require()(LABEL_SQL, label_params(row_id, intent_label,
                                                       outcome_ok))
        if rows == 0:
            raise LabelConflictError(
                f"row {row_id} already labeled — labels are write-once.")


@dataclass
class _Row:
    id: int
    tenant: str
    recorded_at: datetime
    intent_true: str
    intent_pred: str
    confidence: Optional[float]
    complexity: int
    action: str
    outcome_ok: Optional[bool]


class InMemoryDecisionLog:
    """Test/dev fake mirroring the SQL semantics exactly — including the
    guarded label update (rowcount 0 on already-labeled rows)."""

    def __init__(self):
        self.rows: "list[_Row]" = []
        self._next_id = 1

    def execute(self, sql: str, params: tuple) -> int:
        if sql == INSERT_SQL:
            (tenant, recorded_at, intent_true, intent_pred,
             confidence, complexity, action, outcome_ok) = params
            self.rows.append(_Row(self._next_id, tenant, recorded_at,
                                  intent_true, intent_pred, confidence,
                                  complexity, action, outcome_ok))
            self._next_id += 1
            return 1
        if sql == LABEL_SQL:
            intent_label, outcome_ok, row_id = params
            for r in self.rows:
                if r.id == row_id and r.intent_true == UNLABELED \
                        and r.outcome_ok is None:
                    r.intent_true = intent_label
                    r.outcome_ok = outcome_ok
                    return 1
            return 0
        raise DecisionLogError(f"unsupported SQL: {sql!r}")

    def label(self, row_id: int, intent_label: str, outcome_ok: bool) -> None:
        """Same guarded semantics as DecisionLogWriter.label."""
        rows = self.execute(LABEL_SQL, label_params(row_id, intent_label,
                                                    outcome_ok))
        if rows == 0:
            raise LabelConflictError(
                f"row {row_id} already labeled — labels are write-once.")

    def pending(self, tenant: str) -> list:
        return [r for r in self.rows
                if r.tenant == tenant and r.intent_true == UNLABELED]

    def calibration_rows(self, tenant: str) -> list:
        return [r for r in self.rows
                if r.tenant == tenant and r.intent_true != UNLABELED]
