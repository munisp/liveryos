"""Livery Instant Payout DocType — one row per driver instant payout.

Status transitions follow REQUESTED -> PROCESSING -> PAID | FAILED | REJECTED,
enforced at validate() against the saved status (processing may write
the outcome in one save, so any later status is allowed; never backwards).
"""

from __future__ import annotations

from ....funds.instant_payouts import LEGAL_INSTANT_TRANSITIONS
from ..livery_payout_batch.livery_payout_batch import (
    _throw, status_change_problem)

try:
    from frappe.model.document import Document
except ImportError:  # framework-free pytest
    class Document:  # type: ignore
        pass


class LiveryInstantPayout(Document):
    def validate(self):
        before = self.get_doc_before_save() \
            if hasattr(self, "get_doc_before_save") else None
        problem = status_change_problem(
            before.status if before else None, self.status,
            LEGAL_INSTANT_TRANSITIONS, multi_step=True)
        if problem:
            _throw(problem)
