"""Duplicate enquiry/booking detection (Phase 96) — DDPortugal BRD CHN-04.

Flags LIKELY duplicates using agreed fields (customer, date/time, service)
and leaves the decision to a human: matches are REVIEWED before merging,
never auto-merged (BRD: "user can review before merging").

Scoring is transparent and deterministic — every match explains itself
field by field, so a dispatcher can see exactly why two records were
flagged. No fuzzy black box: token overlap for names, exact match for
phone/email, a configurable time window for pickup, and service equality.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Iterable, Optional


class DedupeError(ValueError):
    pass


def _norm_name(raw: str) -> frozenset[str]:
    return frozenset(t for t in "".join(
        c.lower() if c.isalnum() else " " for c in (raw or "")
    ).split() if len(t) > 1)


def _norm_phone(raw: str) -> str:
    return "".join(c for c in (raw or "") if c.isdigit()).lstrip("0")


def _same_phone(a: str, b: str) -> bool:
    """Country-prefix tolerant: equal, or shared national-significant
    tail (last 9+ digits). Never fuzzy below that — a wrong duplicate
    flag is worse than a missed one."""
    if not a or not b:
        return False
    if a == b:
        return True
    tail = min(len(a), len(b))
    return tail >= 9 and a[-tail:] == b[-tail:]


@dataclass(frozen=True)
class Enquiry:
    ref: str
    customer_name: str
    phone: str
    pickup_at: datetime
    service: str
    email: str = ""

    def __post_init__(self):
        # Normalized forms are computed ONCE per record, not once per
        # comparison — without this the create-path gate is quadratic
        # in the number of existing enquiries (found at 25k scale).
        object.__setattr__(self, "_name_tokens",
                           _norm_name(self.customer_name))
        object.__setattr__(self, "_phone_norm", _norm_phone(self.phone))
        object.__setattr__(self, "_service_norm",
                           self.service.strip().lower())


@dataclass(frozen=True)
class DuplicateMatch:
    ref: str
    score: float                     # 0..1
    shared: tuple[str, ...]          # which fields matched and how
    candidate: Enquiry


@dataclass(frozen=True)
class MergeDecision:
    keep_ref: str
    drop_ref: str
    action: str                      # "merge" | "keep_both"
    actor: str
    reason: str
    at: datetime


DEFAULT_WEIGHTS = {"name": 0.30, "phone": 0.30, "time": 0.25,
                   "service": 0.15}


def find_duplicates(new: Enquiry, existing: Iterable[Enquiry], *,
                    window_minutes: int = 120,
                    threshold: float = 0.55,
                    weights: Optional[dict] = None) -> list[DuplicateMatch]:
    """Score every existing record against `new`. Same-ref records are
    never compared against themselves."""
    if not (0 < threshold <= 1):
        raise DedupeError("threshold must be in (0, 1]")
    w = dict(DEFAULT_WEIGHTS if weights is None else weights)
    if abs(sum(w.values()) - 1.0) > 1e-6:
        raise DedupeError("weights must sum to 1.0")
    new_name, new_phone = new._name_tokens, new._phone_norm
    window = timedelta(minutes=window_minutes)
    out = []
    for cand in existing:
        if cand.ref == new.ref:
            continue
        score, shared = 0.0, []
        cand_name = cand._name_tokens
        if new_name and cand_name:
            overlap = len(new_name & cand_name) / len(new_name | cand_name)
            if overlap >= 0.5:
                score += w["name"] * (1 if overlap == 1 else overlap)
                shared.append(f"name:{overlap:.2f}")
        if _same_phone(new_phone, cand._phone_norm):
            score += w["phone"]
            shared.append("phone")
        if new.email and cand.email and \
                new.email.lower() == cand.email.lower():
            score += w["phone"]  # email counts in the contact bucket
            shared.append("email")
        if abs(cand.pickup_at - new.pickup_at) <= window:
            score += w["time"]
            shared.append("time_window")
        if cand._service_norm == new._service_norm:
            score += w["service"]
            shared.append("service")
        if score >= threshold:
            out.append(DuplicateMatch(ref=cand.ref, score=round(score, 3),
                                      shared=tuple(shared), candidate=cand))
    return sorted(out, key=lambda m: (-m.score, m.ref))


class MergeRegister:
    """Append-only record of review decisions (NFR-04 auditability)."""

    def __init__(self) -> None:
        self.decisions: list[MergeDecision] = []

    def decide(self, *, keep_ref: str, drop_ref: str, action: str,
               actor: str, reason: str, at: datetime) -> MergeDecision:
        if action not in ("merge", "keep_both"):
            raise DedupeError(f"unknown action {action!r}")
        if keep_ref == drop_ref:
            raise DedupeError("cannot merge a record into itself")
        if not actor or not reason:
            raise DedupeError("decision requires actor and reason")
        d = MergeDecision(keep_ref, drop_ref, action, actor, reason, at)
        self.decisions.append(d)
        return d

    def merged_away(self, ref: str) -> bool:
        return any(d.drop_ref == ref and d.action == "merge"
                   for d in self.decisions)
