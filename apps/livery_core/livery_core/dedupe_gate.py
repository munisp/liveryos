"""Duplicate-check gate for the booking-create path (Phase 106) —
connects dedupe.py (Phase 96) to enquiry/booking creation: before a
record is created, the gate runs and classifies the outcome:

- ALLOW: no candidate above threshold;
- WARN: candidates exist — creation proceeds but the record is flagged
  for dispatcher review with the match evidence;
- BLOCK: disabled by default (a false block on a real booking is worse
  than a flagged duplicate); enabling it is a per-tenant policy choice.

DDPortugal BRD: CHN-04 ("user can review before merging").
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .dedupe import Enquiry, find_duplicates


class GateVerdict(str, Enum):
    ALLOW = "allow"
    WARN = "warn"
    BLOCK = "block"


@dataclass(frozen=True)
class GateResult:
    verdict: GateVerdict
    matches: tuple
    reason: str


def dedupe_gate(new: Enquiry, existing: list[Enquiry], *,
                warn_threshold: float = 0.55,
                block_threshold: float = 0.95,
                blocking_enabled: bool = False) -> GateResult:
    matches = find_duplicates(new, existing, threshold=warn_threshold)
    if not matches:
        return GateResult(GateVerdict.ALLOW, (),
                          "no likely duplicates above threshold")
    top = matches[0]
    if blocking_enabled and top.score >= block_threshold:
        return GateResult(GateVerdict.BLOCK, tuple(matches),
                          f"score {top.score} >= block threshold "
                          f"{block_threshold} — review before creating")
    return GateResult(GateVerdict.WARN, tuple(matches),
                      f"{len(matches)} likely duplicate(s); strongest "
                      f"{top.ref} at {top.score} — flagged for review, "
                      "not blocked")
