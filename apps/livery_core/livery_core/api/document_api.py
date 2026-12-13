"""Bench surface for driver document upload (Phase AT).

    POST /api/method/livery_core.api.document_api.upload_driver_doc
    GET  /api/method/livery_core.api.document_api.my_documents
    POST /api/method/livery_core.api.document_api.review_document

One ACTIVE document per (driver, kind): re-upload replaces the pending/
rejected one (the compliance sweep only ever reads VERIFIED). A human
reviews; upload alone never makes a driver compliant.
"""

from __future__ import annotations

from datetime import datetime, timezone

DOCTYPE = "Livery Driver Document"


def _import_frappe(fr):
    if fr is not None:
        return fr
    from ..bench_compat import bench  # noqa: PLC0415 — bench only
    return bench()


def _whitelist(fn, methods=("POST",)):
    try:
        import frappe  # noqa: PLC0415
        return frappe.whitelist(methods=list(methods))(fn)
    except ImportError:
        return fn


@_whitelist
def upload_driver_doc(tenant: str, driver_id: str, kind: str,
                      file_url: str, expiry_date: str = "", *,
                      fr=None) -> dict:
    """Store one licence/medical upload as PENDING. Re-upload of the same
    kind replaces the previous record ONLY if it was not VERIFIED — a
    verified document can't be overwritten by a new upload until expiry
    (prevents accidentally losing compliance evidence)."""
    fr = _import_frappe(fr)
    if kind not in ("licence", "medical"):
        raise ValueError(f"unknown document kind {kind!r}")
    key = f"{driver_id}:{kind}"
    existing = fr.get_doc(DOCTYPE, key)
    if existing is not None and existing.verification == "VERIFIED":
        fr.logger("livery.docs").info(
            {"doc": "replace-refused", "key": key})
        return {"doc_key": key, "created": False,
                "reason": "verified document on file — review console "
                          "must expire it first"}
    when = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    fr.get_doc({
        "doctype": DOCTYPE,
        "name": key,
        "doc_key": key,
        "tenant": tenant, "driver_id": driver_id, "kind": kind,
        "file_url": file_url, "expiry_date": expiry_date,
        "uploaded_at": when, "verification": "PENDING",
        "advisory_score": None,
        "advisory_reasons": "",
    }).insert(ignore_permissions=True)
    fr.logger("livery.docs").info({"doc": "uploaded", "key": key})
    return {"doc_key": key, "created": True, "verification": "PENDING"}


def my_documents(driver_id: str, *, fr=None) -> list:
    fr = _import_frappe(fr)
    return [{"kind": d.kind, "verification": d.verification,
             "expiry_date": str(d.expiry_date or ""),
             "uploaded_at": str(d.uploaded_at),
             "advisory_score": getattr(d, "advisory_score", None),
             "advisory_reasons": getattr(d, "advisory_reasons", "")}
            for d in fr.get_all(DOCTYPE, filters={"driver_id": driver_id})]


def record_advisory_score(
    doc_key: str,
    *,
    score: float,
    reasons: list[str],
    verdict: str,
    fr=None,
) -> dict:
    """Record the fraud-pipeline advisory score on a document.
    The document remains PENDING — a human must still review."""
    fr = _import_frappe(fr)
    doc = fr.get_doc(DOCTYPE, doc_key)
    if doc is None:
        raise ValueError(f"unknown document {doc_key}")
    doc.advisory_score = score
    doc.advisory_reasons = "; ".join(reasons)
    doc.advisory_verdict = verdict
    doc.save(ignore_permissions=True)
    fr.logger("livery.docs").info(
        {"doc": "advisory", "key": doc_key,
         "verdict": verdict, "score": score})
    return {"doc_key": doc_key, "advisory_verdict": verdict,
            "advisory_score": score, "advisory_reasons": reasons}


@_whitelist
def review_document(doc_key: str, verdict: str, *, fr=None) -> dict:
    """Human review: VERIFIED or REJECTED. Nothing else — the sweep reads
    VERIFIED only.  Advisory scores are informative; the human decision
    is authoritative."""
    fr = _import_frappe(fr)
    if verdict not in ("VERIFIED", "REJECTED"):
        raise ValueError("verdict must be VERIFIED or REJECTED")
    doc = fr.get_doc(DOCTYPE, doc_key)
    if doc is None:
        raise ValueError(f"unknown document {doc_key}")
    doc.verification = verdict
    doc.save(ignore_permissions=True)
    fr.logger("livery.docs").info({"doc": "reviewed", "key": doc_key,
                                   "verdict": verdict})
    return {"doc_key": doc_key, "verification": verdict}
