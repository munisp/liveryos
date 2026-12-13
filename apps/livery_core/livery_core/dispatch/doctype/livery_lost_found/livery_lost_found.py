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
    def before_insert(self):  # pragma: no cover — bench only
        """Desk-filed cases: fill what the API path sets itself, so ops
        only enter ride, reporter, status and the item."""
        import frappe  # noqa: PLC0415
        from uuid import uuid4  # noqa: PLC0415
        if not self.case_id:
            self.case_id = uuid4().hex[:16]
            self.name = self.case_id
        if not self.tenant and self.ride:
            self.tenant = (frappe.db.get_value("Livery Ride", self.ride,
                                               "livery_tenant") or "")
        if not self.tenant:
            from livery_core.adapters.booking_events import frappe_site_slug  # noqa: PLC0415
            self.tenant = frappe_site_slug()
        if not self.reported_at:
            self.reported_at = frappe.utils.now_datetime()

    def after_insert(self):  # pragma: no cover — bench only
        """Every case — desk or API — crosses to Concierge as
        incident.reported (deduped on the deterministic event id)."""
        import frappe  # noqa: PLC0415
        from livery_core.api.lost_found_api import (  # noqa: PLC0415
            _doc_to_case, _notify_ce_incident, _site_tz)
        _notify_ce_incident(frappe, _doc_to_case(self, _site_tz(frappe)))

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
