"""Livery Traveler — one row per named traveler on a corporate roster."""

from __future__ import annotations

try:
    from frappe.model.document import Document
except ImportError:  # framework-free pytest
    class Document:  # type: ignore
        pass


class LiveryTraveler(Document):
    def validate(self):
        if not self.full_name.strip():
            raise ValueError("traveler name required")
        if not self.contact.strip():
            raise ValueError("traveler contact required — a booking needs "
                             "someone to pick up the phone")
