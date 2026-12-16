"""Airport greeter / crew-assignment manifests.

Incumbent parity (LimoAnywhere airport assistance + greeter workflows):
a per-airport, per-day manifest of arrivals with greeter assignments.

Rules:
- A greeter cannot cover two arrivals inside `window_minutes` of each
  other, and cannot exceed their concurrent-assignment capacity.
- Arrivals no greeter can cover come back in `unassigned` — loudly.
  A manifest with unassigned arrivals is still rendered, with the gap
  printed in the header, never silently dropped.
- Greeting lifecycle is explicit: assigned → greeted | no_show.
  Illegal transitions raise (a no-show cannot become greeted later).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Optional


class ManifestError(ValueError):
    pass


class GreetStatus(str, Enum):
    ASSIGNED = "assigned"
    GREETED = "greeted"
    NO_SHOW = "no_show"


@dataclass(frozen=True)
class Greeter:
    name: str
    capacity: int = 2          # concurrent assignments inside the window


@dataclass(frozen=True)
class Arrival:
    flight: str
    eta: datetime
    passenger: str
    booking_ref: str
    party_size: int = 1


@dataclass
class Assignment:
    arrival: Arrival
    greeter: Optional[str]     # None while unassigned
    status: GreetStatus = GreetStatus.ASSIGNED


def assign_greeters(arrivals: list[Arrival],
                    greeters: list[Greeter],
                    *, window_minutes: int = 30) -> dict:
    """Greedy ETA-order assignment. Returns {"assignments": [...],
    "unassigned": [...]}. A greeter's load at time T = assignments whose
    ETA is within ±window of T."""
    if not greeters:
        return {"assignments": [],
                "unassigned": list(arrivals)} if arrivals else \
               {"assignments": [], "unassigned": []}
    window = timedelta(minutes=window_minutes)
    by_greeter: dict[str, list[datetime]] = {g.name: [] for g in greeters}
    caps = {g.name: g.capacity for g in greeters}
    assignments, unassigned = [], []
    for arr in sorted(arrivals, key=lambda a: a.eta):
        chosen = None
        for g in sorted(greeters, key=lambda g: len(by_greeter[g.name])):
            load = sum(1 for t in by_greeter[g.name]
                       if abs(t - arr.eta) <= window)
            if load < caps[g.name]:
                chosen = g.name
                break
        if chosen is None:
            unassigned.append(arr)
        else:
            by_greeter[chosen].append(arr.eta)
            assignments.append(Assignment(arrival=arr, greeter=chosen))
    return {"assignments": assignments, "unassigned": unassigned}


def transition(a: Assignment, new: GreetStatus) -> Assignment:
    new = GreetStatus(new)
    if a.status != GreetStatus.ASSIGNED:
        raise ManifestError(
            f"cannot move {a.arrival.booking_ref} from {a.status} to {new} "
            "— greeting outcomes are final")
    if new == GreetStatus.ASSIGNED:
        raise ManifestError("already assigned")
    a.status = new
    return a


@dataclass
class Manifest:
    airport: str
    day: datetime
    assignments: list[Assignment] = field(default_factory=list)
    unassigned: list[Arrival] = field(default_factory=list)

    def render(self) -> str:
        lines = [
            f"GREETER MANIFEST — {self.airport} — {self.day:%Y-%m-%d}",
            f"arrivals: {len(self.assignments) + len(self.unassigned)} "
            f"| assigned: {len(self.assignments)} "
            f"| UNASSIGNED: {len(self.unassigned)}",
        ]
        if self.unassigned:
            lines.append("!! coverage gap — these arrivals have NO greeter:")
            for a in sorted(self.unassigned, key=lambda x: x.eta):
                lines.append(f"   {a.eta:%H:%M} {a.flight} "
                             f"{a.passenger} ({a.booking_ref})")
        for a in sorted(self.assignments, key=lambda x: x.arrival.eta):
            arr = a.arrival
            lines.append(
                f"{arr.eta:%H:%M} {arr.flight:<8} {arr.passenger:<24} "
                f"party={arr.party_size:<3} greeter={a.greeter or '—':<16} "
                f"[{a.status.value}] ({arr.booking_ref})")
        return "\n".join(lines)


def build_manifest(airport: str, day: datetime,
                   arrivals: list[Arrival], greeters: list[Greeter],
                   *, window_minutes: int = 30) -> Manifest:
    res = assign_greeters(arrivals, greeters, window_minutes=window_minutes)
    return Manifest(airport=airport, day=day,
                    assignments=res["assignments"],
                    unassigned=res["unassigned"])
