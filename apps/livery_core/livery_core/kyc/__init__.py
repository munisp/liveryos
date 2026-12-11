"""KYC/KYB engine — document OCR, VLM cross-check, liveness, registry screening.

Pipeline per case (individual or business):

  submitted -> document_ocr (PaddleOCR primary; docling layout fallback)
  -> vlm_crosscheck (vision-language model verifies portrait/type/consistency)
  -> liveness (challenge-response anti-spoof)
  -> [businesses: registry + beneficial-owner + sanctions screening]
  -> verified | rejected | manual_review

Honesty rules (same platform discipline):
- NOTHING auto-verifies. Every stage carries engine provenance
  ("paddleocr" | "docling" | "vlm" | "liveness" | "manual_review"), and a
  stage without a configured engine routes to manual_review — never faked.
- Confidence thresholds gate progression; borderline goes to humans.
- GDPR/NDPA data minimization: raw document bytes are processed and
  discarded by the pipeline services; only extracted fields + verdicts +
  hashes persist. Consent is a precondition.
- Liveness challenges are one-time and short-lived — replay is rejected.
"""

from .engine import (
    CaseStatus,
    KycCase,
    KycEngine,
    KycError,
    StageRecord,
    Verdict,
)
from .documents import (
    DocumentExtraction,
    DocumentPipeline,
    DocumentType,
    ExtractionEngine,
    MRZData,
)
from .liveness import (
    LivenessChallenge,
    LivenessResult,
    LivenessVerifier,
    LivenessError,
)
from .kyb import (
    BeneficialOwner,
    CompanyRecord,
    KybError,
    KybScreener,
    ScreeningResult,
)

__all__ = [
    "CaseStatus", "KycCase", "KycEngine", "KycError", "StageRecord", "Verdict",
    "DocumentExtraction", "DocumentPipeline", "DocumentType",
    "ExtractionEngine", "MRZData",
    "LivenessChallenge", "LivenessResult", "LivenessVerifier", "LivenessError",
    "BeneficialOwner", "CompanyRecord", "KybError", "KybScreener",
    "ScreeningResult",
]
