"""Livery Driver Document — licence/medical uploads from the driver app.

Born PENDING; a human reviewer (review console) moves to VERIFIED or
REJECTED. A VERIFIED document's expiry_date is copied onto the Driver
(licence -> Driver.expiry_date, medical -> livery_medical_expiry) when it
is saved, and the daily compliance sweep also reads VERIFIED documents'
expiry_date — an unverified upload NEVER makes a driver compliant.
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


DRIVER_FIELD = {"licence": "expiry_date", "medical": "livery_medical_expiry"}


def driver_update(kind, verification, expiry_date) -> "dict | None":
    """The Driver field to set from this document, or None (only VERIFIED
    documents with an expiry date count)."""
    if verification != "VERIFIED" or not expiry_date or kind not in DRIVER_FIELD:
        return None
    return {DRIVER_FIELD[kind]: expiry_date}


class LiveryDriverDocument(Document):
    def on_update(self):  # pragma: no cover — bench only
        import frappe  # noqa: PLC0415
        upd = driver_update(self.kind, self.verification, self.expiry_date)
        if not upd or not frappe.db.exists("Driver", self.driver_id):
            return
        frappe.db.set_value("Driver", self.driver_id, upd)
        from livery_core.adapters.compliance import (  # noqa: PLC0415
            build_records, evaluate)
        d = frappe.db.get_value(
            "Driver", self.driver_id,
            ["name", "expiry_date", "livery_medical_expiry", "livery_market"],
            as_dict=True)
        docs = frappe.get_all(
            "Livery Driver Document",
            filters={"driver_id": self.driver_id, "verification": "VERIFIED"},
            fields=["driver_id", "kind", "expiry_date", "verification"])
        st = evaluate(build_records([d], docs)[0], frappe.utils.getdate())
        frappe.db.set_value("Driver", self.driver_id,
                            "livery_compliance_valid", 1 if st.compliant else 0)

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
