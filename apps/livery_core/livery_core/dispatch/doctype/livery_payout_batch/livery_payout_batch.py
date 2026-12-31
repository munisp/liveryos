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


def _reachable(legal, start: str) -> set:
    seen, queue = set(), [start]
    while queue:
        for nxt in legal.get(queue.pop(), set()):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return seen


def status_change_problem(previous, new, legal,
                          multi_step: bool = False) -> "str | None":
    """Plain-words reason a status change is refused, or None if allowed.
    previous None = a new record (any known status may be its first).
    multi_step=True also allows a later status reached in one save
    (still forward only)."""
    if new not in legal:
        return f"“{new}” is not a payout status."
    if previous is None or previous == new:
        return None
    allowed_set = _reachable(legal, previous) if multi_step \
        else legal.get(previous, set())
    if new in allowed_set:
        return None
    allowed = sorted(allowed_set)
    if not allowed:
        return (f"This payout is {previous.title()}, so its status can no "
                "longer change.")
    return (f"A payout that is {previous.title()} can only move to "
            + " or ".join(a.title() for a in allowed) + ".")


class LiveryPayoutBatch(Document):
    def validate(self):
        lines = json.loads(self.lines) if isinstance(self.lines, str) \
            else self.lines
        if sum(l["amount_minor"] for l in (lines or [])) != self.total_minor:
            _throw("The total does not match the sum of the payout lines.")
        before = self.get_doc_before_save() \
            if hasattr(self, "get_doc_before_save") else None
        problem = status_change_problem(
            before.status if before else None, self.status, LEGAL_TRANSITIONS)
        if problem:
            _throw(problem)
