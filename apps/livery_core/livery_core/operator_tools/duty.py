"""Driver duty status, time clock, and automated wake-up calls.

Incumbent parity (LimoAnywhere Plus: wake-up calls, time clock, duty
status) without the add-on rent.

Honesty rules:
- The time clock is append-only: corrections are new entries, never edits.
- An unpaired clock-in means hours are UNKNOWN for that window — we
  report it, we don't guess.
- Wake-up calls are REQUESTED through an injected transport; the plan
  records the transport's request id. A plan is "sent", never "answered"
  — acknowledgement must come back explicitly via acknowledge().
- Unacknowledged wake-ups escalate to a human dispatcher before the
  pickup margin is breached. Silence is never treated as success.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Callable, Optional


class DutyError(ValueError):
    pass


class DutyStatus(str, Enum):
    OFF_DUTY = "off_duty"
    ON_DUTY = "on_duty"
    ON_BREAK = "on_break"


@dataclass(frozen=True)
class ClockEntry:
    driver_id: str
    at: datetime
    status: DutyStatus
    note: str = ""


class TimeClock:
    """Append-only driver time clock."""

    def __init__(self) -> None:
        self._entries: list[ClockEntry] = []

    def record(self, driver_id: str, at: datetime, status: DutyStatus,
               note: str = "") -> ClockEntry:
        if not driver_id:
            raise DutyError("driver_id required")
        entry = ClockEntry(driver_id=driver_id, at=at,
                           status=DutyStatus(status), note=note)
        self._entries.append(entry)
        return entry

    def status_at(self, driver_id: str, at: datetime) -> DutyStatus:
        last = OFF = DutyStatus.OFF_DUTY
        for e in self._entries:
            if e.driver_id == driver_id and e.at <= at:
                last = e.status
        return last

    def entries_for(self, driver_id: str) -> list[ClockEntry]:
        return [e for e in self._entries if e.driver_id == driver_id]

    def worked_minutes(self, driver_id: str, day_start: datetime,
                       day_end: datetime) -> tuple[int, list[str]]:
        """Minutes ON_DUTY in [day_start, day_end). Returns (minutes,
        caveats) — an unpaired clock-in yields a caveat, not a guess."""
        evts = [e for e in self.entries_for(driver_id) if e.at <= day_end]
        state = self.status_at(driver_id, day_start)
        cursor, total, caveats = day_start, 0, []
        for e in sorted(evts, key=lambda x: x.at):
            if state == DutyStatus.ON_DUTY:
                total += int((e.at - cursor).total_seconds() // 60)
            state = e.status
            cursor = e.at
        if state == DutyStatus.ON_DUTY:
            total += int((day_end - cursor).total_seconds() // 60)
            caveats.append("shift still open at window end — counted to "
                           "window boundary, actual hours may differ")
        return total, caveats


@dataclass(frozen=True)
class WakeUpPlan:
    booking_ref: str
    driver_id: str
    pickup_at: datetime
    call_at: datetime
    margin_minutes: int
    request_id: Optional[str] = None   # set once the transport accepted it
    acknowledged_at: Optional[datetime] = None

    def acknowledged(self) -> bool:
        return self.acknowledged_at is not None


@dataclass
class _Scheduled:
    plan: WakeUpPlan
    sent: bool = False


class WakeUpScheduler:
    """Schedules a wake-up call lead_minutes before pickup. Transport is
    injected: send_call(driver_id, booking_ref, message) -> request_id.
    escalate(driver_id, booking_ref, reason) pages a human dispatcher.
    Neither is optional at dispatch time — an unwired scheduler REFUSES
    rather than silently skipping a driver's wake-up."""

    def __init__(self, *, send_call: Callable[[str, str, str], str],
                 escalate: Callable[[str, str, str], None],
                 lead_minutes: int = 120,
                 ack_timeout_minutes: int = 10):
        self._send_call = send_call
        self._escalate = escalate
        self.lead = timedelta(minutes=lead_minutes)
        self.ack_timeout = timedelta(minutes=ack_timeout_minutes)
        self._plans: dict[str, _Scheduled] = {}

    def schedule(self, *, booking_ref: str, driver_id: str,
                 pickup_at: datetime, margin_minutes: int = 30) -> WakeUpPlan:
        call_at = pickup_at - self.lead
        plan = WakeUpPlan(booking_ref=booking_ref, driver_id=driver_id,
                          pickup_at=pickup_at, call_at=call_at,
                          margin_minutes=margin_minutes)
        self._plans[booking_ref] = _Scheduled(plan=plan)
        return plan

    def cancel(self, booking_ref: str) -> None:
        self._plans.pop(booking_ref, None)

    def acknowledge(self, booking_ref: str, at: datetime) -> WakeUpPlan:
        sched = self._plans.get(booking_ref)
        if sched is None:
            raise DutyError(f"no wake-up plan for {booking_ref!r}")
        if not sched.sent:
            raise DutyError("cannot acknowledge a call that was never sent")
        sched.plan = WakeUpPlan(**{**sched.plan.__dict__,
                                   "acknowledged_at": at})
        return sched.plan

    def dispatch_due(self, now: datetime) -> dict:
        """Send due wake-ups; escalate unacknowledged ones approaching the
        pickup margin. Returns {"sent": [...], "escalated": [...]}."""
        sent, escalated = [], []
        for ref, sched in list(self._plans.items()):
            plan = sched.plan
            if not sched.sent and now >= plan.call_at:
                if now >= plan.pickup_at:
                    self._escalate(plan.driver_id, ref,
                                   "wake-up window missed entirely — "
                                   "pickup time already passed")
                    escalated.append(ref)
                    self._plans.pop(ref)
                    continue
                rid = self._send_call(
                    plan.driver_id, ref,
                    f"Wake-up: pickup at {plan.pickup_at.isoformat()} "
                    f"for booking {ref}. Reply to acknowledge.")
                sched.plan = WakeUpPlan(**{**sched.plan.__dict__,
                                           "request_id": rid})
                sched.sent = True
                sent.append(ref)
                continue
            if (sched.sent and not sched.plan.acknowledged()
                    and now >= plan.pickup_at
                    - timedelta(minutes=plan.margin_minutes)):
                self._escalate(plan.driver_id, ref,
                               "wake-up not acknowledged inside the pickup "
                               "margin — call the driver directly")
                escalated.append(ref)
        return {"sent": sent, "escalated": escalated}

    def pending(self) -> list[WakeUpPlan]:
        return [s.plan for s in self._plans.values()]
