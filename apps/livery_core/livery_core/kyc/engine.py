"""KYC/KYB verification case state machine.

Drives one subject (individual driver/owner or business tenant/partner)
through the pipeline. Stages gate progression: a stage that fails with high
confidence REJECTS; a stage that is uncertain routes to MANUAL_REVIEW; a
case only verifies when every required stage passes with provenance.

Thresholds are deliberately conservative — a false 'verified' costs far
more than a false 'manual_review'.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

OCR_MIN_CONFIDENCE = 0.75          # field extraction below this -> review
VLM_MIN_CONSISTENCY = 0.80         # doc/portrait/type agreement
LIVENESS_MIN_SCORE = 0.85          # anti-spoof threshold
REGISTRY_MIN_MATCH = 0.90          # company name/number match


class CaseStatus:
    SUBMITTED = "submitted"
    OCR_DONE = "ocr_done"
    CROSSCHECKED = "crosschecked"
    LIVENESS_DONE = "liveness_done"
    SCREENED = "screened"          # business only
    VERIFIED = "verified"
    REJECTED = "rejected"
    MANUAL_REVIEW = "manual_review"


class Verdict:
    PASS = "pass"
    FAIL = "fail"
    REVIEW = "review"


class KycError(RuntimeError):
    pass


@dataclass
class StageRecord:
    stage: str
    verdict: str
    score: Optional[float]
    engine: str                    # provenance — never blank
    detail: str = ""
    at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class KycCase:
    case_id: str
    tenant: str
    subject_type: str              # "individual" | "business"
    subject_ref: str               # stakeholder_id / company registry ref
    market: str                    # PT | NG
    status: str = CaseStatus.SUBMITTED
    stages: list = field(default_factory=list)

    def stage_verdict(self, stage: str) -> Optional[str]:
        for s in reversed(self.stages):
            if s.stage == stage:
                return s.verdict
        return None


# Required stage sequences per subject type. 'screening' only for business.
REQUIRED_STAGES = {
    "individual": ("document_ocr", "vlm_crosscheck", "liveness"),
    "business": ("document_ocr", "vlm_crosscheck", "screening"),
}


class KycEngine:
    """Applies stage verdicts to a case. Pure progression logic — the
    pipeline services (documents/liveness/kyb) produce verdicts, the engine
    decides what they mean. Nothing verifies without all required passes."""

    def __init__(self, *, market: str):
        if market not in ("PT", "NG"):
            raise KycError(f"market must be PT or NG, got {market!r}")
        self.market = market

    def new_case(self, *, case_id: str, tenant: str, subject_type: str,
                 subject_ref: str) -> KycCase:
        if subject_type not in REQUIRED_STAGES:
            raise KycError(f"subject_type must be one of "
                           f"{sorted(REQUIRED_STAGES)}")
        if not case_id or not tenant or not subject_ref:
            raise KycError("case_id, tenant and subject_ref required")
        return KycCase(case_id=case_id, tenant=tenant,
                       subject_type=subject_type, subject_ref=subject_ref,
                       market=self.market)

    def apply(self, case: KycCase, *, stage: str, verdict: str,
              score: Optional[float], engine: str,
              detail: str = "") -> KycCase:
        """Record a stage verdict and advance/route the case."""
        if case.status in (CaseStatus.VERIFIED, CaseStatus.REJECTED):
            raise KycError(f"case {case.case_id} is terminal "
                           f"({case.status}) — no silent rewrites")
        if stage not in REQUIRED_STAGES[case.subject_type]:
            raise KycError(f"stage {stage!r} not required for "
                           f"{case.subject_type} cases")
        if not engine:
            raise KycError("stage engine provenance required — a stage "
                           "without provenance is a stage that didn't run")
        if verdict not in (Verdict.PASS, Verdict.FAIL, Verdict.REVIEW):
            raise KycError(f"unknown verdict {verdict!r}")
        case.stages.append(StageRecord(stage, verdict, score, engine, detail))

        if verdict == Verdict.FAIL:
            case.status = CaseStatus.REJECTED
            return case
        if verdict == Verdict.REVIEW:
            case.status = CaseStatus.MANUAL_REVIEW
            return case

        # PASS — advance to the next stage boundary.
        case.status = {
            "document_ocr": CaseStatus.OCR_DONE,
            "vlm_crosscheck": CaseStatus.CROSSCHECKED,
            "liveness": CaseStatus.LIVENESS_DONE,
            "screening": CaseStatus.SCREENED,
        }[stage]
        if all(case.stage_verdict(s) == Verdict.PASS
               for s in REQUIRED_STAGES[case.subject_type]):
            case.status = CaseStatus.VERIFIED
        return case

    def manual_decision(self, case: KycCase, *, approve: bool,
                        reviewer: str, reason: str) -> KycCase:
        """Human adjudication of a MANUAL_REVIEW case. Reviewer identity and
        reason are mandatory — an anonymous override is not review."""
        if case.status != CaseStatus.MANUAL_REVIEW:
            raise KycError(f"case is {case.status}, not manual_review")
        if not reviewer or not reason:
            raise KycError("reviewer and reason required for manual decision")
        case.stages.append(StageRecord(
            "manual_decision", Verdict.PASS if approve else Verdict.FAIL,
            None, "manual_review", f"{reviewer}: {reason}"))
        case.status = CaseStatus.VERIFIED if approve else CaseStatus.REJECTED
        return case
