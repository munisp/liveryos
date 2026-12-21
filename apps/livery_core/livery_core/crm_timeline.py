"""Lead activity timeline (Phase 104) — DDPortugal BRD CRM-03.

Every lead/enquiry gets a timestamped, append-only activity history:
status changes, follow-ups, notes, conversions. History is reportable —
that is the acceptance criterion.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class TimelineError(ValueError):
    pass


class ActivityKind(str, Enum):
    CREATED = "created"
    STATUS_CHANGE = "status_change"
    FOLLOW_UP = "follow_up"
    NOTE = "note"
    CONVERTED = "converted"
    LOST = "lost"


@dataclass(frozen=True)
class ActivityEvent:
    lead_ref: str
    kind: ActivityKind
    at: datetime
    actor: str
    detail: str

    def __post_init__(self):
        if not self.actor:
            raise TimelineError("actor required — no anonymous activity")


class LeadTimeline:
    def __init__(self) -> None:
        self._events: list[ActivityEvent] = []

    def record(self, *, lead_ref: str, kind: str, at: datetime,
               actor: str, detail: str = "") -> ActivityEvent:
        if not lead_ref:
            raise TimelineError("lead_ref required")
        ev = ActivityEvent(lead_ref, ActivityKind(kind), at, actor, detail)
        self._events.append(ev)
        return ev

    def history(self, lead_ref: str) -> list[ActivityEvent]:
        return sorted((e for e in self._events if e.lead_ref == lead_ref),
                      key=lambda e: e.at)

    def current_status(self, lead_ref: str) -> str | None:
        status = None
        for e in self.history(lead_ref):
            if e.kind == ActivityKind.CREATED and status is None:
                status = "new"
            elif e.kind == ActivityKind.STATUS_CHANGE:
                status = e.detail
            elif e.kind == ActivityKind.CONVERTED:
                status = "converted"
            elif e.kind == ActivityKind.LOST:
                status = "lost"
        return status

    def report(self) -> dict:
        """Funnel counts per lead status + activity totals."""
        leads = {e.lead_ref for e in self._events}
        by_status = {}
        for ref in sorted(leads):
            s = self.current_status(ref) or "new"
            by_status[s] = by_status.get(s, 0) + 1
        by_kind = {}
        for e in self._events:
            by_kind[e.kind.value] = by_kind.get(e.kind.value, 0) + 1
        return {"leads": len(leads), "by_status": by_status,
                "activity_by_kind": by_kind}
