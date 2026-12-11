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


class LiveryDriverDocument(Document):
    def validate(self):
        if self.kind not in ("licence", "medical"):
            raise ValueError(f"unknown document kind {self.kind!r}")
        expected = f"{self.driver_id}:{self.kind}"
        if self.doc_key != expected:
            raise ValueError(f"doc_key {self.doc_key!r} != {expected!r}")
        if not self.file_url:
            raise ValueError("file_url required — an upload with no file "
                             "is not a document")
