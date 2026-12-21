"""Chauffeur performance metrics (Phase 104) — DDPortugal BRD FLT-06.

Computed from the platform's own records: assignments (promised vs
actual pickup), milestone compliance, completed jobs, service feedback.
Per the BRD this is "subject to agreed data policy" — the report states
its inputs so a review can see exactly what each number means.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP


class MetricsError(ValueError):
    pass


@dataclass(frozen=True)
class JobRecord:
    booking_ref: str
    promised_pickup: datetime
    actual_arrival: datetime | None      # at_pickup milestone, if any
    milestones_recorded: frozenset[str]
    completed: bool
    rating: int | None = None            # 1..5 from passenger feedback


EXPECTED_MILESTONES = frozenset(
    {"accepted", "en_route", "at_pickup", "onboard", "completed"})


def chauffeur_metrics(chauffeur_ref: str,
                      jobs: list[JobRecord],
                      *, on_time_grace_minutes: int = 5) -> dict:
    if on_time_grace_minutes < 0:
        raise MetricsError("grace must be >= 0")
    for j in jobs:
        if j.rating is not None and not 1 <= j.rating <= 5:
            raise MetricsError(f"rating out of range for {j.booking_ref}")
    grace = timedelta(minutes=on_time_grace_minutes)
    completed = [j for j in jobs if j.completed]
    with_arrival = [j for j in completed if j.actual_arrival is not None]
    on_time = [j for j in with_arrival
               if j.actual_arrival <= j.promised_pickup + grace]
    if with_arrival:
        punctuality = (Decimal(len(on_time)) / Decimal(len(with_arrival))
                       * 100).quantize(Decimal("0.1"),
                                       rounding=ROUND_HALF_UP)
    else:
        punctuality = None           # no data — not a fabricated 0 or 100
    if completed:
        compliance = (Decimal(sum(
            len(j.milestones_recorded & EXPECTED_MILESTONES)
            for j in completed))
            / Decimal(len(completed) * len(EXPECTED_MILESTONES)) * 100
            ).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    else:
        compliance = None
    ratings = [j.rating for j in jobs if j.rating is not None]
    avg_rating = (Decimal(sum(ratings)) / Decimal(len(ratings))
                  ).quantize(Decimal("0.01"),
                             rounding=ROUND_HALF_UP) if ratings else None
    caveats = []
    if not with_arrival:
        caveats.append("no arrival timestamps — punctuality not "
                       "computable, reported as null")
    return {
        "chauffeur_ref": chauffeur_ref,
        "jobs_total": len(jobs),
        "jobs_completed": len(completed),
        "punctuality_pct": punctuality,
        "status_compliance_pct": compliance,
        "avg_rating": avg_rating,
        "jobs_with_feedback": len(ratings),
        "inputs": f"{len(jobs)} jobs, grace {on_time_grace_minutes} min, "
                  "expected milestones: accepted/en_route/at_pickup/"
                  "onboard/completed",
        "caveats": tuple(caveats),
    }
