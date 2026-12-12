"""Livery Instant Payout DocType — one row per driver instant payout.

Status transitions follow REQUESTED -> PROCESSING -> PAID | FAILED | REJECTED.
"""

from __future__ import annotations

from ....funds.instant_payouts import LEGAL_INSTANT_TRANSITIONS

try:
    from frappe.model.document import Document
except ImportError:  # framework-free pytest
    class Document:  # type: ignore
        pass


class LiveryInstantPayout(Document):
    def validate(self):
        if self.status not in LEGAL_INSTANT_TRANSITIONS:
            raise ValueError(f"unknown instant payout status {self.status!r}")
