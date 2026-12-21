"""FIN-02: booking-linked cost ledger.

Direct trip costs (driver, fuel, tolls, parking, supplier, other) are
recorded per booking with category, evidence reference and approval
status. Lifecycle: draft → approved → locked. Only `approved` costs are
admitted into the contribution formula; `locked` is terminal (billing
closed) — a locked entry cannot be edited, only counter-posted.

Audit (FIN-09): every mutation appends an AuditEvent(actor, action,
reason, at). Entries themselves are never edited in place — a correction
is a new entry that supersedes, preserving the before/after trail.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from typing import Optional

COST_CATEGORIES = frozenset({
    "driver", "fuel", "tolls", "parking", "supplier",
    "waiting_time", "other",
})

_ids = itertools.count(1)


class CostError(ValueError):
    pass


class CostStatus(str, Enum):
    DRAFT = "draft"
    APPROVED = "approved"
    LOCKED = "locked"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"


@dataclass(frozen=True)
class AuditEvent:
    actor: str
    action: str
    reason: str
    at: datetime


@dataclass(frozen=True)
class CostEntry:
    booking_ref: str
    category: str
    amount_minor: int
    currency: str
    entry_id: int = field(default_factory=lambda: next(_ids))
    supplier: str = ""
    evidence_ref: str = ""          # receipt / document reference
    status: CostStatus = CostStatus.DRAFT
    note: str = ""
    supersedes: Optional[int] = None

    def __post_init__(self):
        if self.category not in COST_CATEGORIES:
            raise CostError(f"unknown cost category {self.category!r}")
        if not isinstance(self.amount_minor, int):
            raise CostError("cost amounts must be integer minor units")
        if self.amount_minor < 0:
            raise CostError("negative cost — record a refund as positive "
                            "revenue-side adjustment instead")
        object.__setattr__(self, "currency", self.currency.upper())


class CostLedger:
    """Append-only ledger of cost entries with approval workflow."""

    def __init__(self) -> None:
        self._entries: dict[int, CostEntry] = {}
        self._by_booking: dict[str, list[int]] = {}
        self.audit: list[AuditEvent] = []

    def record(self, *, actor: str, at: datetime, **kwargs) -> CostEntry:
        entry = CostEntry(**kwargs)
        self._entries[entry.entry_id] = entry
        self._by_booking.setdefault(entry.booking_ref, []).append(
            entry.entry_id)
        self.audit.append(AuditEvent(actor, "record",
                                     kwargs.get("note", ""), at))
        return entry

    def _transition(self, entry_id: int, new: CostStatus,
                    allowed: set[CostStatus], actor: str, reason: str,
                    at: datetime) -> CostEntry:
        entry = self._entries.get(entry_id)
        if entry is None:
            raise CostError(f"unknown cost entry {entry_id}")
        if entry.status not in allowed:
            raise CostError(
                f"cannot move entry {entry_id} from {entry.status} to "
                f"{new} — allowed from {sorted(s.value for s in allowed)}")
        if new in (CostStatus.APPROVED, CostStatus.LOCKED) and not reason:
            raise CostError(f"{new.value} requires a reason")
        updated = replace(entry, status=new)
        self._entries[entry_id] = updated
        self.audit.append(AuditEvent(actor, new.value, reason, at))
        return updated

    def approve(self, entry_id: int, *, actor: str, reason: str,
                at: datetime) -> CostEntry:
        return self._transition(entry_id, CostStatus.APPROVED,
                                {CostStatus.DRAFT}, actor, reason, at)

    def reject(self, entry_id: int, *, actor: str, reason: str,
               at: datetime) -> CostEntry:
        if not reason:
            raise CostError("rejection requires a reason")
        return self._transition(entry_id, CostStatus.REJECTED,
                                {CostStatus.DRAFT}, actor, reason, at)

    def lock(self, entry_id: int, *, actor: str, reason: str,
             at: datetime) -> CostEntry:
        return self._transition(entry_id, CostStatus.LOCKED,
                                {CostStatus.APPROVED}, actor, reason, at)

    def correct(self, entry_id: int, *, actor: str, reason: str,
                at: datetime, **changes) -> CostEntry:
        """Corrections never edit: the old entry is superseded and a new
        draft entry (linked via `supersedes`) carries the fix."""
        old = self._entries.get(entry_id)
        if old is None:
            raise CostError(f"unknown cost entry {entry_id}")
        if old.status in (CostStatus.LOCKED,):
            raise CostError("locked entries can only be counter-posted "
                            "via the billing adjustment flow, not corrected")
        if not reason:
            raise CostError("correction requires a reason")
        data = {**{k: getattr(old, k) for k in
                   ("booking_ref", "category", "amount_minor", "currency",
                    "supplier", "evidence_ref", "note")},
                **changes, "supersedes": old.entry_id}
        new = self.record(actor=actor, at=at, **data)
        self._entries[entry_id] = replace(old, status=CostStatus.SUPERSEDED)
        self.audit.append(AuditEvent(actor, "supersede", reason, at))
        return new

    def approved_for_booking(self, booking_ref: str,
                             currency: str) -> list[CostEntry]:
        """The FIN-03 input set: approved (or locked) costs for one
        booking, in its own currency. A cost in any other currency
        surfaces as an error — it is never silently converted."""
        out = []
        for eid in self._by_booking.get(booking_ref, []):
            e = self._entries[eid]
            if e.status not in (CostStatus.APPROVED, CostStatus.LOCKED):
                continue
            if e.currency != currency.upper():
                raise CostError(
                    f"cost entry {e.entry_id} is {e.currency} but booking "
                    f"{booking_ref} is {currency} — refusing to blend")
            out.append(e)
        return sorted(out, key=lambda e: e.entry_id)

    def completeness(self, booking_ref: str) -> dict:
        """FIN-03 §22 support: which categories are still only in draft —
        authorized users review completeness before sign-off."""
        drafts = [e.category for e in self._entries.values()
                  if e.booking_ref == booking_ref
                  and e.status == CostStatus.DRAFT]
        return {"booking_ref": booking_ref,
                "draft_categories": sorted(set(drafts)),
                "complete": not drafts}
