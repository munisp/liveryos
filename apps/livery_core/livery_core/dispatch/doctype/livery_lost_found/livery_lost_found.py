"""Livery Lost Found — document class (Phase AN-3).

Transition law mirrors dispatch/lost_found.py — the console may suggest
matches; only a human moves a case to MATCHED/RETURNED.
"""

from __future__ import annotations

from ...lost_found import LEGAL_TRANSITIONS, assert_transition  # noqa: F401

try:
    from frappe.model.document import Document  # noqa: PLC0415 bench only
except ImportError:  # pytest without a bench
    class Document:  # type: ignore[no-redef]
        pass


class LiveryLostFound(Document):
    def validate(self):  # pragma: no cover — bench only
        import frappe  # noqa: PLC0415
        if self.is_new():
            if self.status not in ("LOST", "FOUND"):
                frappe.throw("a case is born LOST or FOUND")
            return
        previous = frappe.db.get_value("Livery Lost Found", self.name,
                                       "status")
        try:
            assert_transition(previous, self.status)
        except Exception as e:
            frappe.throw(str(e))
