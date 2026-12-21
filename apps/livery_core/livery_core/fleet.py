"""Fleet master data (Phase 95) — DDPortugal BRD §5.7 FLT-01/03.

FLT-01: vehicle profiles — registration, category, capacity, features,
        operational status and documents.
FLT-03: maintenance, inspection, insurance and document expiry tracking
        with reminders and a clear expired/expiring view.

Also lays the groundwork for FLT-04 (utilisation & downtime):
utilisation_report() computes available / booked / downtime minutes
over a window from booking and maintenance intervals.

Rules:
- Status transitions are guarded; DECOMMISSIONED is terminal — a
  decommissioned vehicle never quietly comes back.
- Every change appends an audit event (actor, action, reason, at).
- Document reminders never silently drop: expired documents are
  reported separately from merely-expiring ones.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from enum import Enum
from typing import Optional


class FleetError(ValueError):
    pass


class VehicleStatus(str, Enum):
    ACTIVE = "active"
    MAINTENANCE = "maintenance"
    DECOMMISSIONED = "decommissioned"


DOC_KINDS = frozenset({"insurance", "inspection", "registration",
                       "taxi_license", "other"})


@dataclass(frozen=True)
class VehicleDocument:
    kind: str
    expires_on: date
    reference: str = ""

    def __post_init__(self):
        if self.kind not in DOC_KINDS:
            raise FleetError(f"unknown document kind {self.kind!r}")


@dataclass(frozen=True)
class FleetAuditEvent:
    actor: str
    action: str
    reason: str
    at: datetime


@dataclass
class VehicleProfile:
    registration: str
    category: str
    capacity: int
    features: frozenset[str] = frozenset()
    status: VehicleStatus = VehicleStatus.ACTIVE
    documents: list[VehicleDocument] = field(default_factory=list)
    audit: list[FleetAuditEvent] = field(default_factory=list)

    def __post_init__(self):
        if not self.registration:
            raise FleetError("registration required")
        if self.capacity < 1:
            raise FleetError("capacity must be >= 1")
        self.status = VehicleStatus(self.status)

    def set_status(self, new: VehicleStatus, *, actor: str, reason: str,
                   at: datetime) -> None:
        new = VehicleStatus(new)
        if self.status == VehicleStatus.DECOMMISSIONED:
            raise FleetError(
                f"{self.registration} is decommissioned — terminal state")
        if new == self.status:
            raise FleetError(f"already {new.value}")
        if new == VehicleStatus.DECOMMISSIONED and not reason:
            raise FleetError("decommission requires a reason")
        self.status = new
        self.audit.append(FleetAuditEvent(actor, f"status:{new.value}",
                                          reason, at))

    def add_document(self, doc: VehicleDocument, *, actor: str,
                     at: datetime, reason: str = "") -> None:
        self.documents.append(doc)
        self.audit.append(FleetAuditEvent(actor, f"document:{doc.kind}",
                                          reason, at))

    def document_report(self, on: date,
                        remind_within_days: int = 30) -> dict:
        expired, expiring = [], []
        for d in self.documents:
            if d.expires_on < on:
                expired.append(d)
            elif d.expires_on <= on + timedelta(days=remind_within_days):
                expiring.append(d)
        return {
            "registration": self.registration,
            "expired": sorted(expired, key=lambda d: d.expires_on),
            "expiring": sorted(expiring, key=lambda d: d.expires_on),
            "road_legal": not expired and self.status != VehicleStatus.DECOMMISSIONED,
        }


def utilisation_report(registration: str,
                       window_start: datetime, window_end: datetime,
                       booked: list[tuple[datetime, datetime]],
                       maintenance: list[tuple[datetime, datetime]]
                       ) -> dict:
    """FLT-04 groundwork. Intervals are clipped to the window; booked and
    maintenance time are merged so overlap is never double-counted.
    available = window - booked ∪ maintenance."""
    if window_end <= window_start:
        raise FleetError("window must be positive")

    def clip(iv):
        s, e = iv
        s, e = max(s, window_start), min(e, window_end)
        return (s, e) if e > s else None

    def merged_minutes(intervals):
        ivs = sorted(i for i in (clip(x) for x in intervals) if i)
        total, cur_s, cur_e = 0, None, None
        for s, e in ivs:
            if cur_e is None or s > cur_e:
                if cur_e is not None:
                    total += (cur_e - cur_s).total_seconds()
                cur_s, cur_e = s, e
            else:
                cur_e = max(cur_e, e)
        if cur_e is not None:
            total += (cur_e - cur_s).total_seconds()
        return int(total // 60)

    window_min = int((window_end - window_start).total_seconds() // 60)
    busy = merged_minutes(list(booked) + list(maintenance))
    downtime = merged_minutes(maintenance)
    return {
        "registration": registration,
        "window_minutes": window_min,
        "booked_or_down_minutes": busy,
        "downtime_minutes": downtime,
        "available_minutes": window_min - busy,
        "utilisation_pct": round(100 * (busy - downtime) / window_min, 2),
    }
