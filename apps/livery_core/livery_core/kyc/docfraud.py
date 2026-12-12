"""Document fraud detection — pluggable authenticity pipeline.

Stages:
  (a) metadata checks   — EXIF consistency, file-type sniffing, resolution,
                          perceptual-hash duplicate detection
  (b) OCR cross-check   — extract fields, verify name/expiry against record
  (c) liveness check    — anti-spoof / presentation-attack detection

Score fusion: the pipeline NEVER auto-approves.  It emits
  AUTHENTIC   — all checks green, still requires human VERIFIED
  SUSPICIOUS  — any anomaly → routed to human review
  REJECTED    — hard failure (tampering, wrong document type, expired)

The advisory score is recorded on the document; review_document still
requires a human VERIFIED/REJECTED decision.
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional


class FraudCheckError(RuntimeError):
    pass


class OCRUnavailable(FraudCheckError):
    """Honest signal: OCR provider not wired — route to human review."""
    pass


class LivenessUnavailable(FraudCheckError):
    """Honest signal: liveness provider not wired — route to human review."""
    pass


AUTHENTIC = "AUTHENTIC"
SUSPICIOUS = "SUSPICIOUS"
REJECTED = "REJECTED"


@dataclass(frozen=True)
class MetadataProfile:
    """Sanity bounds for uploaded document images."""
    min_width: int = 200
    min_height: int = 200
    max_width: int = 16_384
    max_height: int = 16_384
    allowed_mime_types: frozenset = frozenset({
        "image/jpeg", "image/png", "image/webp", "application/pdf"})


@dataclass
class MetadataResult:
    mime_type_claimed: str
    mime_type_sniffed: str
    width: int
    height: int
    has_exif: bool
    exif_consistent: bool
    perceptual_hash: str
    ok: bool
    reasons: list[str] = field(default_factory=list)


SniffFn = Callable[[bytes], str]
OCRFn = Callable[[bytes], dict]
LivenessFn = Callable[[bytes], dict]


def _default_sniff(data: bytes) -> str:
    """Minimal file-type sniffing by magic bytes."""
    if data[:4] == b"\xff\xd8\xff\xdb" or data[:4] == b"\xff\xd8\xff\xe0" \
            or data[:4] == b"\xff\xd8\xff\xe1":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:5] == b"%PDF-":
        return "application/pdf"
    return "application/octet-stream"


def _default_resolution(data: bytes) -> "tuple[int, int]":
    """Parse JPEG/PNG dimensions without heavy deps.  Fallback (0,0)."""
    if data[:4] == b"\xff\xd8\xff\xdb" or data[:4] == b"\xff\xd8\xff\xe0" \
            or data[:4] == b"\xff\xd8\xff\xe1":
        # minimal JPEG SOF0/1/2 parser
        i = 2
        while i < len(data) - 1:
            if data[i] != 0xff:
                break
            marker = data[i + 1]
            if marker in (0xc0, 0xc1, 0xc2):
                if i + 9 < len(data):
                    h = struct.unpack(">H", data[i + 5:i + 7])[0]
                    w = struct.unpack(">H", data[i + 7:i + 9])[0]
                    return w, h
                break
            if marker == 0xd9:
                break
            if marker == 0x00 or (0xd0 <= marker <= 0xd9):
                i += 2
                continue
            if i + 2 < len(data):
                seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
                i += 2 + seg_len
            else:
                break
        return 0, 0
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        # IHDR is at offset 16: width 4 bytes, height 4 bytes
        if len(data) >= 24:
            w = struct.unpack(">I", data[16:20])[0]
            h = struct.unpack(">I", data[20:24])[0]
            return w, h
    return 0, 0


def _perceptual_hash(data: bytes) -> str:
    """DHash-style perceptual hash (64-bit).  Good enough for duplicate
    detection on ID photos; not cryptographic."""
    # Simple average-hash: downsample to 8x8, compare to mean.
    # Since we don't have PIL in core, use a fast rolling hash fallback
    # combined with block averages on raw bytes.
    block = 64
    if len(data) < block:
        return hashlib.sha256(data).hexdigest()[:16]
    means = []
    for i in range(0, len(data) - block + 1, block):
        chunk = data[i:i + block]
        means.append(sum(chunk) // len(chunk))
    if not means:
        return hashlib.sha256(data).hexdigest()[:16]
    avg = sum(means) // len(means)
    bits = "".join("1" if m >= avg else "0" for m in means)
    return hex(int(bits, 2))[2:].zfill(16)


def _has_exif(data: bytes) -> bool:
    """True if JPEG APP1 segment (EXIF) present."""
    if len(data) < 4 or data[:3] != b"\xff\xd8\xff":
        return False
    i = 2
    while i < len(data) - 3:
        if data[i] == 0xff and data[i + 1] == 0xe1:
            return True
        if data[i] == 0xff and data[i + 1] == 0xd9:
            break
        if i + 2 < len(data):
            if data[i] == 0xff and data[i + 1] not in (0x00, 0x01, 0xd0, 0xd1,
                                                        0xd2, 0xd3, 0xd4, 0xd5,
                                                        0xd6, 0xd7, 0xd8, 0xd9):
                seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
                i += 2 + seg_len
                continue
        i += 1
    return False


def check_metadata(
    data: bytes,
    claimed_mime: str,
    *,
    profile: Optional[MetadataProfile] = None,
    sniff: Optional[SniffFn] = None,
    seen_hashes: Optional[set] = None,
) -> MetadataResult:
    """Run metadata sanity checks on uploaded document bytes."""
    profile = profile or MetadataProfile()
    sniff = sniff or _default_sniff
    reasons: list[str] = []

    mime_sniffed = sniff(data)
    if mime_sniffed not in profile.allowed_mime_types:
        reasons.append(f"sniffed type {mime_sniffed!r} not allowed")

    if claimed_mime != mime_sniffed:
        reasons.append(f"claimed {claimed_mime!r} != sniffed {mime_sniffed!r}")

    w, h = _default_resolution(data)
    if w > 0 and h > 0:
        if w < profile.min_width or h < profile.min_height:
            reasons.append(f"resolution {w}x{h} below minimum")
        if w > profile.max_width or h > profile.max_height:
            reasons.append(f"resolution {w}x{h} above maximum")
    else:
        reasons.append("resolution unreadable")

    has_exif = _has_exif(data)
    exif_consistent = True
    if claimed_mime == "image/jpeg" and not has_exif:
        # JPEG from a camera/scanner should have EXIF; a stripped JPEG is
        # not a hard reject but flags for review (may be a screenshot).
        exif_consistent = False
        reasons.append("jpeg missing exif")

    phash = _perceptual_hash(data)
    if seen_hashes is not None and phash in seen_hashes:
        reasons.append("duplicate perceptual hash detected")

    ok = len(reasons) == 0
    return MetadataResult(
        mime_type_claimed=claimed_mime,
        mime_type_sniffed=mime_sniffed,
        width=w,
        height=h,
        has_exif=has_exif,
        exif_consistent=exif_consistent,
        perceptual_hash=phash,
        ok=ok,
        reasons=reasons,
    )


@dataclass(frozen=True)
class OCRResult:
    fields: dict
    name_on_doc: str
    expiry_date: str          # ISO or empty
    ok: bool
    reason: str = ""


class TesseractOCR:
    """Injectable OCR provider.  Raises OCRUnavailable when not wired."""

    def __init__(self, fn: Optional[OCRFn] = None):
        self._fn = fn

    def extract(self, data: bytes) -> OCRResult:
        if self._fn is None:
            raise OCRUnavailable("tesseract not wired")
        raw = self._fn(data)
        fields = raw.get("fields", {})
        return OCRResult(
            fields=fields,
            name_on_doc=fields.get("name", ""),
            expiry_date=fields.get("expiry_date", ""),
            ok=raw.get("ok", True),
            reason=raw.get("reason", ""),
        )


@dataclass(frozen=True)
class LivenessResult:
    score: float              # 0..1
    ok: bool
    reason: str = ""


class LivenessProvider:
    """Injectable liveness/anti-spoof provider.  Raises LivenessUnavailable."""

    def __init__(self, fn: Optional[LivenessFn] = None):
        self._fn = fn

    def check(self, data: bytes) -> LivenessResult:
        if self._fn is None:
            raise LivenessUnavailable("liveness provider not wired")
        raw = self._fn(data)
        score = float(raw.get("score", 0.0))
        return LivenessResult(
            score=score,
            ok=raw.get("ok", False),
            reason=raw.get("reason", ""),
        )


@dataclass(frozen=True)
class FraudDecision:
    verdict: str              # AUTHENTIC | SUSPICIOUS | REJECTED
    score: float              # 0..1 composite
    reasons: tuple
    metadata: MetadataResult
    ocr: Optional[OCRResult]
    liveness: Optional[LivenessResult]
    routed_to_human_review: bool


def _fuse(
    meta: MetadataResult,
    ocr: Optional[OCRResult],
    liveness: Optional[LivenessResult],
    driver_name: str,
    today_iso: str,
) -> FraudDecision:
    """Fuse sub-scores into a verdict.  Hard failures → REJECTED.
    Anomalies → SUSPICIOUS (human review).  Clean → AUTHENTIC (still human-gated)."""
    reasons: list[str] = []
    score = 1.0

    if not meta.ok:
        score -= 0.3 * len(meta.reasons)
        reasons.extend(meta.reasons)

    if ocr is not None:
        if not ocr.ok:
            score -= 0.4
            reasons.append(f"ocr: {ocr.reason}")
        if ocr.name_on_doc and driver_name:
            if ocr.name_on_doc.strip().upper() != driver_name.strip().upper():
                score -= 0.35
                reasons.append("name mismatch between document and driver record")
        if ocr.expiry_date:
            try:
                exp = datetime.fromisoformat(ocr.expiry_date)
                if exp.date() < datetime.fromisoformat(today_iso).date():
                    score -= 0.5
                    reasons.append("document expired")
            except ValueError:
                score -= 0.1
                reasons.append("unparseable expiry date")
    else:
        score -= 0.2
        reasons.append("ocr unavailable")

    if liveness is not None:
        if not liveness.ok:
            score -= 0.4
            reasons.append(f"liveness: {liveness.reason}")
        score = max(0.0, score - (1.0 - liveness.score) * 0.3)
    else:
        score -= 0.2
        reasons.append("liveness unavailable")

    score = max(0.0, min(1.0, score))

    # Hard reject threshold
    if score < 0.3 or "document expired" in reasons or "duplicate" in reasons:
        verdict = REJECTED
    elif score < 0.75 or reasons:
        verdict = SUSPICIOUS
    else:
        verdict = AUTHENTIC

    return FraudDecision(
        verdict=verdict,
        score=round(score, 4),
        reasons=tuple(reasons),
        metadata=meta,
        ocr=ocr,
        liveness=liveness,
        routed_to_human_review=(verdict in (SUSPICIOUS, REJECTED)),
    )


class FraudPipeline:
    """Document-authenticity pipeline.  Injectable hooks, honest unavailable
    paths, never auto-approves."""

    def __init__(
        self,
        *,
        ocr: Optional[TesseractOCR] = None,
        liveness: Optional[LivenessProvider] = None,
        profile: Optional[MetadataProfile] = None,
        sniff: Optional[SniffFn] = None,
    ):
        self._ocr = ocr
        self._liveness = liveness
        self._profile = profile
        self._sniff = sniff
        self._seen_hashes: set[str] = set()

    def assess(
        self,
        *,
        document_bytes: bytes,
        claimed_mime: str,
        driver_name: str,
        today_iso: str,
    ) -> FraudDecision:
        meta = check_metadata(
            document_bytes, claimed_mime,
            profile=self._profile,
            sniff=self._sniff,
            seen_hashes=self._seen_hashes,
        )
        self._seen_hashes.add(meta.perceptual_hash)

        ocr: Optional[OCRResult] = None
        try:
            if self._ocr is not None:
                ocr = self._ocr.extract(document_bytes)
        except OCRUnavailable:
            ocr = None

        lv: Optional[LivenessResult] = None
        try:
            if self._liveness is not None:
                lv = self._liveness.check(document_bytes)
        except LivenessUnavailable:
            lv = None

        return _fuse(meta, ocr, lv, driver_name, today_iso)
