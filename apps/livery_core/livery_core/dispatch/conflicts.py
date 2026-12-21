"""Assignment conflict detection (Phase 98) — DDPortugal BRD DSP-03/BKG-06.

Two checks the board previously lacked:
1. CONFIGURABLE BUFFERS: two assignments for the same chauffeur or
   vehicle must respect a turnaround buffer between them (default
   30 min, configurable per tenant). Overlap is always a conflict;
   inside-buffer is flagged per policy mode.
2. WORKING HOURS: a chauffeur's weekly schedule (per-weekday windows);
   assignments outside it are flagged — never silently accepted.

Mode is explicit: "warn" returns conflicts for the dispatcher to
override with a reason; "prevent" refuses. The default for a fleet
operator is "warn" — the BRD asks the system to warn OR prevent, and
warn keeps the human in charge with an auditable flag.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from enum import Enum


class ConflictError(ValueError):
    pass


class ConflictKind(str, Enum):
    OVERLAP = "overlap"
    INSIDE_BUFFER = "inside_buffer"
    OUTSIDE_SCHEDULE = "outside_schedule"


class Mode(str, Enum):
    WARN = "warn"
    PREVENT = "prevent"


@dataclass(frozen=True)
class AssignmentWindow:
    booking_ref: str
    resource_id: str          # chauffeur or vehicle id
    start: datetime
    end: datetime

    def __post_init__(self):
        if self.end <= self.start:
            raise ConflictError("window must be positive")


@dataclass(frozen=True)
class Conflict:
    kind: ConflictKind
    other_ref: str
    detail: str


def detect_conflicts(candidate: AssignmentWindow,
                     existing: list[AssignmentWindow],
                     *, buffer_minutes: int = 30,
                     mode: Mode = Mode.WARN) -> list[Conflict]:
    """Same-resource conflicts only. In WARN mode inside-buffer is
    reported; in PREVENT mode it raises."""
    if buffer_minutes < 0:
        raise ConflictError("buffer must be >= 0")
    mode = Mode(mode)
    buffer = timedelta(minutes=buffer_minutes)
    out = []
    for other in existing:
        if other.resource_id != candidate.resource_id:
            continue
        if other.booking_ref == candidate.booking_ref:
            continue
        if candidate.start < other.end and other.start < candidate.end:
            out.append(Conflict(
                ConflictKind.OVERLAP, other.booking_ref,
                f"overlaps {other.booking_ref} "
                f"({other.start:%H:%M}–{other.end:%H:%M})"))
            continue
        gap = min(abs(candidate.start - other.end),
                  abs(other.start - candidate.end))
        if gap < buffer:
            c = Conflict(
                ConflictKind.INSIDE_BUFFER, other.booking_ref,
                f"only {int(gap.total_seconds() // 60)} min from "
                f"{other.booking_ref} — buffer is {buffer_minutes} min")
            if mode == Mode.PREVENT:
                raise ConflictError(c.detail)
            out.append(c)
    return sorted(out, key=lambda c: c.other_ref)


@dataclass(frozen=True)
class ShiftWindow:
    """One weekday's working window: (weekday 0=Mon..6=Sun, start, end).
    Overnight shifts (end < start) span midnight."""
    weekday: int
    start: time
    end: time

    def __post_init__(self):
        if not 0 <= self.weekday <= 6:
            raise ConflictError("weekday must be 0..6")

    def covers(self, at_start: datetime, at_end: datetime) -> bool:
        if at_start.date() != at_end.date():
            return self._covers_overnight(at_start, at_end)
        if at_start.weekday() != self.weekday:
            return False
        if self.end > self.start:
            return self.start <= at_start.time() and at_end.time() <= self.end
        return at_start.time() >= self.start or at_end.time() <= self.end

    def _covers_overnight(self, s: datetime, e: datetime) -> bool:
        # overnight shift: assignment must start on our weekday after
        # start and end before end on the following day
        return (self.end <= self.start and s.weekday() == self.weekday
                and s.time() >= self.start
                and (e.date() - s.date()).days <= 1
                and e.time() <= self.end)


def check_schedule(candidate: AssignmentWindow,
                   shifts: list[ShiftWindow]) -> list[Conflict]:
    """Empty shift list = no schedule constraint (documented choice:
    absence of data is not a violation)."""
    if not shifts:
        return []
    if any(s.covers(candidate.start, candidate.end) for s in shifts):
        return []
    return [Conflict(ConflictKind.OUTSIDE_SCHEDULE, candidate.booking_ref,
                     f"assignment {candidate.start:%a %H:%M}–"
                     f"{candidate.end:%a %H:%M} is outside all "
                     f"{len(shifts)} configured shift windows")]
