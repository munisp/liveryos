"""Incoming-call screen pop: caller-ID → the booking the dispatcher
should be looking at BEFORE picking up.

Incumbent parity (LimoAnywhere screen pop / caller-ID integration).
Pure lookup over an injected booking directory — this module never
queries a phone network itself; the telephony layer hands it the caller
number and the dispatch store hands it bookings.

Honesty rules:
- Unknown caller → found=False with a reason. The dispatcher sees
  "no active booking", never a guessed record.
- Phone matching is exact on normalized digits (E.164-ish): we strip
  formatting, we do NOT fuzzy-match (a wrong pop is worse than none).
- Only ACTIVE statuses pop. A completed/cancelled booking ringing in is
  reported as "no active booking" with the terminal ref noted, so the
  dispatcher isn't blind but isn't misled either.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable, Optional

ACTIVE_STATUSES = frozenset({
    "QUOTED", "ASSIGNED", "EN_ROUTE", "AT_PICKUP", "IN_PROGRESS",
})
TERMINAL_STATUSES = frozenset({"COMPLETED", "INVOICED", "CANCELLED", "NO_SHOW"})


class ScreenPopError(ValueError):
    pass


@dataclass(frozen=True)
class CallerBooking:
    ref: str
    passenger: str
    phone: str
    pickup_at: datetime
    status: str
    pickup_address: str = ""


@dataclass(frozen=True)
class ScreenPopResult:
    caller: str
    found: bool
    primary: Optional[CallerBooking]
    also: tuple[CallerBooking, ...] = field(default_factory=tuple)
    terminal_refs: tuple[str, ...] = field(default_factory=tuple)
    reason: str = ""


def normalize_phone(raw: str) -> str:
    """Digits plus a single leading '+'. Empty after strip → error."""
    s = (raw or "").strip()
    if not s:
        raise ScreenPopError("empty caller number")
    s = re.sub(r"[\s\-().]", "", s)
    if s.startswith("00"):
        s = "+" + s[2:]
    digits = re.sub(r"[^\d+]", "", s)
    if not re.fullmatch(r"\+?\d{5,15}", digits):
        raise ScreenPopError(f"unparseable caller number {raw!r}")
    return digits


def _same_line(a: str, b: str) -> bool:
    """Exact match, tolerating a leading '+' on either side only."""
    return a.lstrip("+") == b.lstrip("+")


def screen_pop(caller_number: str,
               bookings: Iterable[CallerBooking],
               *, now: datetime) -> ScreenPopResult:
    caller = normalize_phone(caller_number)
    active, terminal = [], []
    for b in bookings:
        if not _same_line(caller, normalize_phone(b.phone)):
            continue
        if b.status in ACTIVE_STATUSES:
            active.append(b)
        elif b.status in TERMINAL_STATUSES:
            terminal.append(b)
    active.sort(key=lambda b: b.pickup_at)
    if not active:
        return ScreenPopResult(
            caller=caller, found=False, primary=None,
            terminal_refs=tuple(b.ref for b in terminal),
            reason=("no active booking for caller"
                    + (f"; terminal bookings: {len(terminal)}"
                       if terminal else "")))
    return ScreenPopResult(
        caller=caller, found=True,
        primary=active[0],
        also=tuple(active[1:]),
        terminal_refs=tuple(b.ref for b in terminal),
        reason="" if len(active) == 1
        else f"{len(active)} active bookings — primary = soonest pickup")


def render_pop(result: ScreenPopResult) -> str:
    """One-glance dispatcher line for the console."""
    if not result.found:
        extra = (f" (terminal: {', '.join(result.terminal_refs)})"
                 if result.terminal_refs else "")
        return f"SCREEN POP {result.caller}: {result.reason}{extra}"
    p = result.primary
    line = (f"SCREEN POP {result.caller}: {p.passenger} · {p.ref} · "
            f"{p.status} · pickup {p.pickup_at:%Y-%m-%d %H:%M}"
            + (f" @ {p.pickup_address}" if p.pickup_address else ""))
    if result.also:
        line += f" | also: {', '.join(b.ref for b in result.also)}"
    return line
