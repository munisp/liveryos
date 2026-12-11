"""Review queue — permission-gated, reason-requiring, tenant-isolated
labeling over the Jev decision log."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from ..adapters.jev.decision_log import LabelConflictError, UNLABELED
from ..adapters.jev.triage import INTENTS
from ..onboarding.stakeholders import StakeholderRegistry, StakeholderStatus


REVIEW_LABEL_PERMISSION = "reviews.label"


class ReviewError(RuntimeError):
    pass


class ReviewPermissionError(ReviewError):
    pass


@dataclass(frozen=True)
class PendingItem:
    row_id: int
    recorded_at: str
    intent_pred: str
    confidence: Optional[float]      # None = fallback-rules provenance
    complexity: Optional[int]
    action: str


@dataclass(frozen=True)
class ReviewStats:
    pending: int
    labeled: int
    label_conflicts: int


@dataclass(frozen=True)
class LabelAuditEntry:
    row_id: int
    tenant: str
    reviewer: str
    intent_label: str
    outcome_ok: bool
    reason: str
    at: str


class ReviewQueue:
    """Store protocol: any object with .pending(tenant), .label(...),
    .calibration_rows(tenant) — InMemoryDecisionLog in tests, the SQL
    executor-backed writer in production."""

    def __init__(self, *, store, registry: StakeholderRegistry):
        self._store = store
        self._registry = registry
        self.audit: list = []
        self._conflicts = 0

    # ---- queue read ----

    def pending(self, tenant: str, reviewer: str) -> tuple:
        self._require_reviewer(tenant, reviewer)
        rows = self._store.pending(tenant)
        return tuple(PendingItem(
            row_id=r.id, recorded_at=str(r.recorded_at),
            intent_pred=r.intent_pred, confidence=r.confidence,
            complexity=r.complexity, action=r.action) for r in rows)

    # ---- labeling ----

    def label(self, tenant: str, row_id: int, *, reviewer: str,
              intent_label: str, outcome_ok: bool, reason: str) -> str:
        self._require_reviewer(tenant, reviewer)
        if intent_label not in INTENTS:
            raise ReviewError(
                f"intent label {intent_label!r} not in the INTENTS "
                f"taxonomy — calibration needs a shared vocabulary, "
                f"not free text")
        if not reason or not reason.strip():
            raise ReviewError("a label without a reason cannot be "
                              "audited — reason required")
        # Tenant isolation: the row must belong to this tenant's queue.
        if row_id not in {r.id for r in self._store.pending(tenant)}:
            raise ReviewError(
                f"row {row_id} is not pending for tenant {tenant!r} — "
                f"cross-tenant labeling is refused")
        try:
            self._store.label(row_id, intent_label, outcome_ok)
        except LabelConflictError:
            self._conflicts += 1
            raise ReviewError(
                f"row {row_id} was already labeled by another reviewer "
                f"— labels are write-once; the first label stands")
        self.audit.append(LabelAuditEntry(
            row_id=row_id, tenant=tenant, reviewer=reviewer,
            intent_label=intent_label, outcome_ok=outcome_ok,
            reason=reason.strip(),
            at=datetime.now(timezone.utc).isoformat()))
        return "labeled"

    # ---- stats ----

    def stats(self, tenant: str, reviewer: str) -> ReviewStats:
        self._require_reviewer(tenant, reviewer)
        return ReviewStats(
            pending=len(self._store.pending(tenant)),
            labeled=len(self._store.calibration_rows(tenant)),
            label_conflicts=self._conflicts)

    # ---- internals ----

    def _require_reviewer(self, tenant: str, reviewer: str) -> None:
        if not reviewer:
            raise ReviewPermissionError("reviewer identity required — "
                                        "anonymous labeling is not review")
        if self._registry.tenant != tenant:
            raise ReviewPermissionError(
                f"registry is scoped to {self._registry.tenant!r}, not "
                f"{tenant!r} — cross-tenant review is refused")
        sh = self._registry.get(reviewer)
        if sh is None:
            raise ReviewPermissionError(
                f"{reviewer!r} is not a stakeholder of tenant {tenant!r}")
        if sh.status != StakeholderStatus.ACTIVE:
            raise ReviewPermissionError(
                f"reviewer {reviewer!r} is {sh.status} — only ACTIVE "
                f"stakeholders may label")
        if REVIEW_LABEL_PERMISSION not in sh.permissions:
            raise ReviewPermissionError(
                f"role {sh.role!r} lacks {REVIEW_LABEL_PERMISSION} — "
                f"review needs operational context, not just seniority")
