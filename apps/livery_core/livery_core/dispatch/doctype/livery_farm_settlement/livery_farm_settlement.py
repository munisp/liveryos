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


def _throw(message: str) -> None:
    """frappe.throw on a bench (a plain message, not a server error);
    ValueError in framework-free pytest."""
    try:
        import frappe  # noqa: PLC0415
        throw = getattr(frappe, "throw", None)
    except ImportError:
        throw = None
    if throw:
        throw(message)
    raise ValueError(message)


class LiveryFarmSettlement(Document):
    def validate(self):
        if self.direction not in ("farm_out", "farm_in"):
            _throw("Choose whether the job was passed to a partner or taken "
                   "from a partner.")
        expected = f"{self.booking_ref}:{self.direction}:{self.partner_ref}"
        if self.settlement_key != expected:
            _throw("The settlement reference does not match this booking, "
                   "direction and partner.")
        priced = self.partner_minor is not None and \
            self.operator_minor is not None
        if priced and self.partner_minor + self.operator_minor != \
                self.gross_minor:
            _throw("The partner's share and our share must add up to the "
                   "total.")
