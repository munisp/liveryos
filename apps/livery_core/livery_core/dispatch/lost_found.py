"""Lost & found workflow (Phase AN-3; GA parity gap).

GA chauffeurs report lost/found property to the back office. Ours is a
state machine with matching: a LOST report and a FOUND report on the same
ride are candidate matches; the console (or scheduled sweep) scores them
and a human confirms — automation suggests, never auto-resolves property.

Legal graph (terminal states are terminal):
    LOST      -> SEARCHING | CLOSED_NOT_FOUND
    FOUND     -> HELD
    SEARCHING -> MATCHED | CLOSED_NOT_FOUND
    HELD      -> MATCHED | DISPOSED
    MATCHED   -> RETURNED
    RETURNED / CLOSED_NOT_FOUND / DISPOSED -> (terminal)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

LEGAL_TRANSITIONS = {
    "LOST": {"SEARCHING", "CLOSED_NOT_FOUND"},
    "FOUND": {"HELD"},
    "SEARCHING": {"MATCHED", "CLOSED_NOT_FOUND"},
    "HELD": {"MATCHED", "DISPOSED"},
    "MATCHED": {"RETURNED"},
    "RETURNED": set(),
    "CLOSED_NOT_FOUND": set(),
    "DISPOSED": set(),
}

REPORTER_DRIVER = "driver"
REPORTER_PASSENGER = "passenger"


class LostFoundError(ValueError):
    pass


def can_transition(current: str, target: str) -> bool:
    return target in LEGAL_TRANSITIONS.get(current, set())


def assert_transition(current: str, target: str) -> None:
    if current == target:
        return
    if not can_transition(current, target):
        raise LostFoundError(
            f"case cannot go {current} -> {target} — legal next: "
            f"{sorted(LEGAL_TRANSITIONS.get(current, ())) or 'none (terminal)'}")


@dataclass(frozen=True)
class LostFoundCase:
    case_id: str
    tenant: str
    ride: str
    reporter: str                  # driver | passenger
    status: str                    # LOST | FOUND at birth
    description: str
    reported_at: datetime
    contact: str = ""
    matched_case: Optional[str] = None

    def __post_init__(self):
        if self.status not in ("LOST", "FOUND"):
            raise LostFoundError("a case is born LOST or FOUND")
        if self.reporter not in (REPORTER_DRIVER, REPORTER_PASSENGER):
            raise LostFoundError("reporter must be driver or passenger")
        if not self.description.strip():
            raise LostFoundError("description required — 'stuff' is not "
                                 "a matchable report")


_STOP = {"a", "an", "the", "my", "of", "in", "on", "with", "and", "is"}


def _tokens(text: str) -> set:
    return {t.strip(".,;:!?()").lower() for t in text.split()} - _STOP


def match_score(a: LostFoundCase, b: LostFoundCase) -> float:
    """0..1 — same ride is the strongest signal, then token overlap.
    Only LOST×FOUND pairs score; LOST×LOST is two passengers, not a match."""
    if a.tenant != b.tenant or {a.status, b.status} != {"LOST", "FOUND"}:
        return 0.0
    ta, tb = _tokens(a.description), _tokens(b.description)
    overlap = len(ta & tb) / max(1, len(ta | tb))
    ride_boost = 0.5 if a.ride and a.ride == b.ride else 0.0
    return min(1.0, ride_boost + 0.5 * overlap)


def suggest_matches(case: LostFoundCase, candidates: list,
                    threshold: float = 0.6) -> list:
    """Ranked candidate matches above threshold — a HUMAN confirms
    (MATCHED transition is a console action, never automatic)."""
    scored = [(match_score(case, c), c) for c in candidates]
    return [c for s, c in sorted(scored, key=lambda p: -p[0])
            if s >= threshold]
