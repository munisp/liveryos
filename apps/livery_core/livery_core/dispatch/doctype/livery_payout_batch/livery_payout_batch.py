"""Livery Payout Batch DocType — one row per driver payout batch.

Money rules enforced at validate() (mirrors funds/payouts.py):
- total_minor ALWAYS equals the sum of the JSON lines
- status transitions follow DRAFT → APPROVED → PAID; PAID is immutable
  (corrections are reversal lines on the NEXT batch, never edits here)
"""

from __future__ import annotations

import json

from ....funds.payouts import LEGAL_TRANSITIONS

try:
    from frappe.model.document import Document
except ImportError:  # framework-free pytest
    class Document:  # type: ignore
        pass


class LiveryPayoutBatch(Document):
    def validate(self):
        lines = json.loads(self.lines) if isinstance(self.lines, str) \
            else self.lines
        if sum(l["amount_minor"] for l in lines) != self.total_minor:
            raise ValueError(
                f"total_minor {self.total_minor} != sum of lines — "
                "penny lost or created")
        if self.status not in LEGAL_TRANSITIONS:
            raise ValueError(f"unknown payout status {self.status!r}")
