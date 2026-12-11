"""Document extraction pipeline — PaddleOCR primary, docling layout fallback,
VLM cross-check.

PaddleOCR (PaddlePaddle, Apache-2.0) runs the OCR; docling (IBM, MIT) parses
layout for structured fields on complex documents; a vision-language model
cross-checks portrait presence, document type and field consistency.

Transport injection mirrors the payments/jev adapters: the wire clients are
injectable; tests wire fakes. Engine provenance labels every extraction —
"paddleocr" | "docling" | "vlm". A pipeline with NO engine raises
NotConfiguredError and the case routes to manual_review upstream — we never
fabricate extraction.

Data minimization: the pipeline returns extracted FIELDS + a sha256 document
hash. Raw bytes are processed by the service and discarded — they never
persist in the platform.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Callable, Optional

Transport = Callable[[str, str, dict, dict, float], "tuple[int, dict]"]


class DocumentError(RuntimeError):
    pass


class NotConfiguredError(DocumentError):
    pass


class DocumentType:
    PASSPORT = "passport"
    NATIONAL_ID = "national_id"         # PT Cartão de Cidadão / NG NIN slip
    DRIVERS_LICENSE = "drivers_license"
    COMPANY_REGISTRY = "company_registry"   # KYB: certificado/commercial registry
    ALLOWED_BY_MARKET = {
        "PT": (PASSPORT, NATIONAL_ID, DRIVERS_LICENSE, COMPANY_REGISTRY),
        "NG": (PASSPORT, NATIONAL_ID, DRIVERS_LICENSE, COMPANY_REGISTRY),
    }


@dataclass(frozen=True)
class MRZData:
    """Parsed machine-readable zone (passports/IDs)."""
    document_number: str
    birth_date: str                    # YYMMDD as printed
    expiry_date: str
    nationality: str

    def expired(self, yyMMdd_today: str) -> bool:
        """Expiry check on the PRINTED values — arithmetic stays in code,
        never in the VLM."""
        return self.expiry_date < yyMMdd_today


@dataclass(frozen=True)
class ExtractionEngine:
    name: str                          # provenance label
    transport: Transport
    endpoint: str


@dataclass
class DocumentExtraction:
    fields: dict                       # name -> extracted text
    field_confidence: dict             # name -> 0..1
    doc_type_detected: str
    mrz: Optional[MRZData]
    engine: str                        # provenance
    document_hash: str                 # sha256 of source bytes (dedupe/audit)
    mean_confidence: float


class DocumentPipeline:
    """Runs OCR -> (layout fallback) -> VLM cross-check."""

    def __init__(self, *, ocr: Optional[ExtractionEngine] = None,
                 layout: Optional[ExtractionEngine] = None,
                 vlm: Optional[ExtractionEngine] = None,
                 timeout_s: float = 30.0):
        self._ocr = ocr
        self._layout = layout
        self._vlm = vlm
        self._timeout = timeout_s

    def extract(self, *, document_bytes: bytes, doc_type: str,
                market: str) -> DocumentExtraction:
        if not document_bytes:
            raise DocumentError("empty document — nothing to extract")
        if doc_type not in DocumentType.ALLOWED_BY_MARKET.get(market, ()):
            raise DocumentError(
                f"doc type {doc_type!r} not accepted for market {market}")
        doc_hash = hashlib.sha256(document_bytes).hexdigest()

        if self._ocr is not None:
            engine = self._ocr
            payload = {"doc_type": doc_type, "market": market,
                       "document_b64": _b64(document_bytes)}
            status, body = engine.transport(
                "POST", f"{engine.endpoint}/ocr", payload, {}, self._timeout)
            if status != 200:
                raise DocumentError(f"ocr service status {status}")
        elif self._layout is not None:
            engine = self._layout     # docling layout parse as fallback
            status, body = engine.transport(
                "POST", f"{engine.endpoint}/parse",
                {"doc_type": doc_type, "document_b64": _b64(document_bytes)},
                {}, self._timeout)
            if status != 200:
                raise DocumentError(f"layout service status {status}")
        else:
            raise NotConfiguredError(
                "no OCR/layout engine configured — route to manual_review, "
                "never fabricate extraction")

        fields = body.get("fields")
        conf = body.get("field_confidence")
        if not isinstance(fields, dict) or not isinstance(conf, dict):
            raise DocumentError(f"unparseable extraction response: {body!r}")
        for k, v in conf.items():
            if not (0.0 <= float(v) <= 1.0):
                raise DocumentError(f"field confidence for {k!r} out of range")
        mean_conf = (sum(float(v) for v in conf.values()) / len(conf)
                     if conf else 0.0)
        mrz = None
        if body.get("mrz"):
            m = body["mrz"]
            mrz = MRZData(document_number=str(m.get("document_number", "")),
                          birth_date=str(m.get("birth_date", "")),
                          expiry_date=str(m.get("expiry_date", "")),
                          nationality=str(m.get("nationality", "")))
        return DocumentExtraction(
            fields=fields, field_confidence={k: float(v) for k, v in conf.items()},
            doc_type_detected=str(body.get("doc_type_detected", doc_type)),
            mrz=mrz, engine=engine.name, document_hash=doc_hash,
            mean_confidence=round(mean_conf, 4))

    def crosscheck(self, *, extraction: DocumentExtraction,
                   portrait_bytes: Optional[bytes],
                   declared: dict) -> "tuple[str, float, str]":
        """VLM consistency check: does the document agree with the declared
        identity (name, doc type, portrait present)? Returns
        (verdict, consistency_score, detail). verdict: pass|fail|review.
        Without a VLM engine -> 'review' with labeled provenance."""
        if self._vlm is None:
            return ("review", 0.0,
                    "no VLM engine configured — human cross-check required")
        payload = {
            "fields": extraction.fields,
            "declared": declared,
            "doc_type": extraction.doc_type_detected,
            "portrait_b64": _b64(portrait_bytes) if portrait_bytes else None,
        }
        status, body = self._vlm.transport(
            "POST", f"{self._vlm.endpoint}/crosscheck", payload, {},
            self._timeout)
        if status != 200:
            raise DocumentError(f"vlm service status {status}")
        score = float(body.get("consistency", 0.0))
        if not (0.0 <= score <= 1.0):
            raise DocumentError(f"vlm consistency out of range: {score}")
        verdict = str(body.get("verdict", "review"))
        if verdict not in ("pass", "fail", "review"):
            raise DocumentError(f"vlm returned unknown verdict {verdict!r}")
        return verdict, score, str(body.get("detail", ""))


def _b64(b: bytes) -> str:
    import base64
    return base64.b64encode(b).decode()
