"""Livery Farm Settlement DocType — one row per settled farm job.

Append-only money record: rows are created when a farmed booking settles
and never edited afterwards (corrections are new, reversing settlements).
settlement_key = "{booking_ref}:{direction}:{partner_ref}" makes producer
retries idempotent by schema (unique constraint → duplicate-key error,
never a duplicate row), same discipline as the event outbox.
"""

from __future__ import annotations

try:
    from frappe.model.document import Document
except ImportError:  # framework-free pytest
    class Document:  # type: ignore
        pass


class LiveryFarmSettlement(Document):
    def validate(self):
        if self.direction not in ("farm_out", "farm_in"):
            raise ValueError(f"unknown direction {self.direction!r}")
        expected = f"{self.booking_ref}:{self.direction}:{self.partner_ref}"
        if self.settlement_key != expected:
            raise ValueError(
                f"settlement_key {self.settlement_key!r} != {expected!r}")
        priced = self.partner_minor is not None and \
            self.operator_minor is not None
        if priced and self.partner_minor + self.operator_minor != \
                self.gross_minor:
            raise ValueError(
                f"shares {self.partner_minor}+{self.operator_minor} "
                f"!= gross {self.gross_minor} — penny lost or created")
