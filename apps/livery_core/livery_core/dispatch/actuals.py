"""Trip actuals auto-capture (Phase 99) — DDPortugal BRD DSP-08.

After completion, a job must contain the actuals billing and cost
reporting need: real start/end, waiting time, distance, and exceptions.

Inputs are the platform's own records:
- milestone events (accepted / en_route / at_pickup / onboard /
  completed) with timestamps;
- the chauffeur position track for the trip window.

Waiting time is detected from dwell: a contiguous interval where the
chauffeur moved less than `dwell_radius_m` while ON scene (after
at_pickup, before onboard). Distance is the haversine sum over the
track. Gaps and inconsistencies become EXCEPTIONS, never silent zeros.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from math import asin, cos, radians, sin, sqrt


class ActualsError(ValueError):
    pass


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371000.0
    p1, p2 = radians(lat1), radians(lat2)
    dp, dl = radians(lat2 - lat1), radians(lng2 - lng1)
    a = sin(dp / 2) ** 2 + cos(p1) * cos(p2) * sin(dl / 2) ** 2
    return 2 * r * asin(sqrt(a))


@dataclass(frozen=True)
class Milestone:
    kind: str
    at: datetime


@dataclass(frozen=True)
class Position:
    lat: float
    lng: float
    at: datetime


@dataclass(frozen=True)
class ActualReport:
    booking_ref: str
    started_at: datetime | None
    completed_at: datetime | None
    waiting_minutes: int
    distance_km: float
    exceptions: tuple[str, ...] = field(default_factory=tuple)


def compute_actuals(booking_ref: str,
                    milestones: list[Milestone],
                    positions: list[Position],
                    *, dwell_radius_m: float = 100.0,
                    dwell_min_minutes: int = 3,
                    gap_minutes: int = 10) -> ActualReport:
    by_kind = {}
    for m in sorted(milestones, key=lambda x: x.at):
        by_kind.setdefault(m.kind, m.at)
    started = by_kind.get("onboard") or by_kind.get("en_route")
    completed = by_kind.get("completed")
    exceptions = []
    if started is None:
        exceptions.append("no start milestone (en_route/onboard) — "
                          "actual start unknown")
    if completed is None:
        exceptions.append("no completed milestone")
    if started and completed and completed < started:
        exceptions.append("completed before start — timestamps suspect")
    track = sorted(positions, key=lambda p: p.at)
    # distance
    dist_m, gaps = 0.0, 0
    for a, b in zip(track, track[1:]):
        if (b.at - a.at) > timedelta(minutes=gap_minutes):
            gaps += 1
        dist_m += haversine_m(a.lat, a.lng, b.lat, b.lng)
    if gaps:
        exceptions.append(
            f"{gaps} position gap(s) over {gap_minutes} min — distance "
            "is a lower bound")
    if len(track) < 2:
        exceptions.append("insufficient position data for distance")
    # waiting: dwell between at_pickup and onboard
    waiting_s = 0
    anchor_start = by_kind.get("at_pickup")
    anchor_end = by_kind.get("onboard")
    if anchor_start and anchor_end and len(track) >= 2:
        window = [p for p in track if anchor_start <= p.at <= anchor_end]
        dwell_start, anchor_pos = None, None
        for p in window:
            if anchor_pos is None:
                dwell_start, anchor_pos = p.at, p
                continue
            if haversine_m(anchor_pos.lat, anchor_pos.lng,
                           p.lat, p.lng) <= dwell_radius_m:
                continue
            if (p.at - dwell_start) >= timedelta(minutes=dwell_min_minutes):
                waiting_s += (p.at - dwell_start).total_seconds()
            dwell_start, anchor_pos = p.at, p
        if dwell_start and anchor_end > dwell_start:
            if (anchor_end - dwell_start) >= timedelta(
                    minutes=dwell_min_minutes):
                waiting_s += (anchor_end - dwell_start).total_seconds()
    return ActualReport(
        booking_ref=booking_ref,
        started_at=started, completed_at=completed,
        waiting_minutes=int(waiting_s // 60),
        distance_km=round(dist_m / 1000, 2),
        exceptions=tuple(exceptions),
    )
