"""Livery Driver Document — licence/medical uploads from the driver app.

Born PENDING; a human reviewer (review console) moves to VERIFIED or
REJECTED. The compliance sweep reads VERIFIED documents' expiry_date as
the driver's licence_expiry/medical_expiry — an unverified upload NEVER
makes a driver compliant.
"""

from __future__ import annotations

try:
    from frappe.model.document import Document
except ImportError:  # framework-free pytest
    class Document:  # type: ignore
        pass


def _fail(msg: str):
    """frappe.throw on a bench (a clear message, not a 500); ValueError in pytest."""
    try:
        import frappe  # noqa: PLC0415
        throw = getattr(frappe, "throw", None)
    except ImportError:
        throw = None
    if throw:
        throw(msg)
    raise ValueError(msg)


class LiveryDriverDocument(Document):
    def before_insert(self):
        # The key is always "<driver_id>:<kind>". The driver app sends it;
        # someone recording a document in the back office should not have
        # to type it, so fill it in (autoname is field:doc_key, which runs
        # right after before_insert).
        if not self.doc_key and self.driver_id and self.kind:
            self.doc_key = f"{self.driver_id}:{self.kind}"

    def validate(self):
        if self.kind not in ("licence", "medical"):
            _fail(f"unknown document kind {self.kind!r}")
        expected = f"{self.driver_id}:{self.kind}"
        if self.doc_key != expected:
            _fail(f"doc_key {self.doc_key!r} != {expected!r}: the key is the "
                  "chauffeur ID and the kind, e.g. HR-DRI-0001:licence")
        if not self.file_url:
            _fail("file_url required — an upload with no file "
                  "is not a document")
