"""Document fraud detection tests — metadata, OCR, liveness, fusion,
human-review routing, and api wiring."""
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_frappe  # noqa: E402
from livery_core.api import document_api  # noqa: E402
from livery_core.kyc.docfraud import (  # noqa: E402
    AUTHENTIC,
    FraudCheckError,
    FraudDecision,
    FraudPipeline,
    LivenessProvider,
    LivenessUnavailable,
    MetadataProfile,
    OCRUnavailable,
    REJECTED,
    SUSPICIOUS,
    TesseractOCR,
    check_metadata,
)


# --- metadata ---

def _jpeg_bytes(width: int = 800, height: int = 600) -> bytes:
    """Build a minimal valid JPEG with SOF0 and APP1 (EXIF)."""
    import struct
    # SOI + APP1 marker with dummy EXIF
    app1 = b"\xff\xe1" + struct.pack(">H", 14) + b"Exif\x00\x00" + b"A" * 6
    # DQT (minimal)
    dqt = b"\xff\xdb" + struct.pack(">H", 67) + b"\x00" + bytes([16] * 64)
    # SOF0
    sof0 = b"\xff\xc0" + struct.pack(">H", 11) + b"\x08"
    sof0 += struct.pack(">H", height) + struct.pack(">H", width) + b"\x01\x01\x11\x00"
    # DHT (minimal)
    dht = b"\xff\xc4" + struct.pack(">H", 31) + b"\x00"
    dht += bytes([0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0])
    dht += bytes([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])
    # SOS + EOI
    sos = b"\xff\xda" + struct.pack(">H", 8) + b"\x01\x01\x00\x00\x3f\x00"
    scan = b"\x7f" * 8
    eoi = b"\xff\xd9"
    return b"\xff\xd8" + app1 + dqt + sof0 + dht + sos + scan + eoi


def test_metadata_tampering_caught():
    data = _jpeg_bytes()
    # honest jpeg
    r = check_metadata(data, "image/jpeg")
    assert r.ok

    # claimed png but is jpeg
    r2 = check_metadata(data, "image/png")
    assert not r2.ok
    assert "claimed" in " ".join(r2.reasons)


def test_resolution_sanity():
    data = _jpeg_bytes(width=50, height=50)
    r = check_metadata(data, "image/jpeg",
                       profile=MetadataProfile(min_width=100, min_height=100))
    assert not r.ok
    assert "below minimum" in " ".join(r.reasons)


def test_duplicate_hash_caught():
    data = _jpeg_bytes()
    seen = set()
    r1 = check_metadata(data, "image/jpeg", seen_hashes=seen)
    assert r1.ok
    seen.add(r1.perceptual_hash)
    r2 = check_metadata(data, "image/jpeg", seen_hashes=seen)
    assert not r2.ok
    assert "duplicate" in " ".join(r2.reasons)


def test_exif_missing_on_jpeg():
    # JPEG without APP1
    import struct
    dqt = b"\xff\xdb" + struct.pack(">H", 67) + b"\x00" + bytes([16] * 64)
    sof0 = b"\xff\xc0" + struct.pack(">H", 11) + b"\x08"
    sof0 += struct.pack(">H", 600) + struct.pack(">H", 800) + b"\x01\x01\x11\x00"
    sos = b"\xff\xda" + struct.pack(">H", 8) + b"\x01\x01\x00\x00\x3f\x00"
    data = b"\xff\xd8" + dqt + sof0 + sos + b"\x7f" * 8 + b"\xff\xd9"
    r = check_metadata(data, "image/jpeg")
    assert not r.ok
    assert "jpeg missing exif" in r.reasons


# --- OCR / liveness unavailable ---

def test_ocr_unavailable_honest():
    ocr = TesseractOCR(fn=None)
    with pytest.raises(OCRUnavailable):
        ocr.extract(b"data")


def test_liveness_unavailable_honest():
    lv = LivenessProvider(fn=None)
    with pytest.raises(LivenessUnavailable):
        lv.check(b"data")


def test_ocr_extracts_when_wired():
    def fake_ocr(data):
        return {"fields": {"name": "JOAO SILVA", "expiry_date": "2030-06-01"},
                "ok": True}
    ocr = TesseractOCR(fn=fake_ocr)
    res = ocr.extract(b"img")
    assert res.name_on_doc == "JOAO SILVA"
    assert res.expiry_date == "2030-06-01"


# --- fusion ---

def test_fusion_authentic_all_green():
    pipe = FraudPipeline(
        ocr=TesseractOCR(fn=lambda d: {
            "fields": {"name": "JOAO SILVA", "expiry_date": "2030-06-01"},
            "ok": True}),
        liveness=LivenessProvider(fn=lambda d: {"score": 0.95, "ok": True}),
    )
    dec = pipe.assess(
        document_bytes=_jpeg_bytes(),
        claimed_mime="image/jpeg",
        driver_name="JOAO SILVA",
        today_iso="2025-01-01",
    )
    assert dec.verdict == AUTHENTIC
    assert dec.score >= 0.75
    assert not dec.routed_to_human_review


def test_fusion_suspicious_on_name_mismatch():
    pipe = FraudPipeline(
        ocr=TesseractOCR(fn=lambda d: {
            "fields": {"name": "MARIA SILVA", "expiry_date": "2030-06-01"},
            "ok": True}),
        liveness=LivenessProvider(fn=lambda d: {"score": 0.95, "ok": True}),
    )
    dec = pipe.assess(
        document_bytes=_jpeg_bytes(),
        claimed_mime="image/jpeg",
        driver_name="JOAO SILVA",
        today_iso="2025-01-01",
    )
    assert dec.verdict == SUSPICIOUS
    assert "name mismatch" in " ".join(dec.reasons)
    assert dec.routed_to_human_review


def test_fusion_rejected_on_expired():
    pipe = FraudPipeline(
        ocr=TesseractOCR(fn=lambda d: {
            "fields": {"name": "JOAO SILVA", "expiry_date": "2020-06-01"},
            "ok": True}),
        liveness=LivenessProvider(fn=lambda d: {"score": 0.95, "ok": True}),
    )
    dec = pipe.assess(
        document_bytes=_jpeg_bytes(),
        claimed_mime="image/jpeg",
        driver_name="JOAO SILVA",
        today_iso="2025-01-01",
    )
    assert dec.verdict == REJECTED
    assert "expired" in " ".join(dec.reasons)


def test_fusion_suspicious_when_unavailable():
    pipe = FraudPipeline()  # no ocr, no liveness
    dec = pipe.assess(
        document_bytes=_jpeg_bytes(),
        claimed_mime="image/jpeg",
        driver_name="JOAO SILVA",
        today_iso="2025-01-01",
    )
    assert dec.verdict == SUSPICIOUS
    assert "ocr unavailable" in dec.reasons
    assert "liveness unavailable" in dec.reasons
    assert dec.routed_to_human_review


def test_fusion_rejected_on_metadata_tamper():
    pipe = FraudPipeline(
        ocr=TesseractOCR(fn=lambda d: {
            "fields": {"name": "JOAO SILVA", "expiry_date": "2030-06-01"},
            "ok": True}),
        liveness=LivenessProvider(fn=lambda d: {"score": 0.95, "ok": True}),
    )
    data = _jpeg_bytes()
    dec = pipe.assess(
        document_bytes=data,
        claimed_mime="image/png",  # wrong claim
        driver_name="JOAO SILVA",
        today_iso="2025-01-01",
    )
    assert dec.verdict in (SUSPICIOUS, REJECTED)
    assert dec.routed_to_human_review


# --- API wiring ---

def test_api_records_advisory_score():
    fr = fake_frappe.make_frappe()
    document_api.upload_driver_doc(
        "acme", "drv-1", "licence", "https://cdn.example/licence.jpg",
        expiry_date="2030-01-01", fr=fr)

    r = document_api.record_advisory_score(
        "drv-1:licence", score=0.45,
        reasons=["name mismatch", "jpeg missing exif"],
        verdict=SUSPICIOUS, fr=fr)
    assert r["advisory_verdict"] == SUSPICIOUS
    assert r["advisory_score"] == 0.45

    doc = fr.get_doc("Livery Driver Document", "drv-1:licence")
    assert doc.advisory_score == 0.45
    assert "name mismatch" in doc.advisory_reasons


def test_review_still_requires_human_verified_or_rejected():
    fr = fake_frappe.make_frappe()
    document_api.upload_driver_doc(
        "acme", "drv-1", "licence", "https://cdn.example/licence.jpg",
        fr=fr)
    document_api.record_advisory_score(
        "drv-1:licence", score=0.95, reasons=[],
        verdict=AUTHENTIC, fr=fr)

    # human gate preserved: advisory AUTHENTIC does NOT auto-verify
    doc = fr.get_doc("Livery Driver Document", "drv-1:licence")
    assert doc.verification == "PENDING"

    with pytest.raises(ValueError, match="VERIFIED or REJECTED"):
        document_api.review_document("drv-1:licence", "APPROVED", fr=fr)

    r = document_api.review_document("drv-1:licence", "VERIFIED", fr=fr)
    assert r["verification"] == "VERIFIED"
