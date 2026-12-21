"""Notification delivery receipts (Phase 99) — DDPortugal BRD TRK-06.

Where the provider supports it, the system records sent/failed status
and gives a retry or manual-follow-up indication. This tracker is the
receipt half: providers' webhooks (WhatsApp/SMS) call record_receipt();
the report groups messages by state and lists anything needing a human.

Rules:
- A receipt for an unknown message is REFUSED — we never fabricate a
  record for a message we didn't send.
- State machine: sent → delivered → read (terminal), or sent → failed
  (terminal). Undelivered = sent with no terminal receipt after
  `stale_minutes` — surfaced for manual follow-up, never auto-resolved.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum


class ReceiptError(ValueError):
    pass


class Delivery(str, Enum):
    SENT = "sent"
    DELIVERED = "delivered"
    READ = "read"
    FAILED = "failed"


_ALLOWED = {
    Delivery.SENT: {Delivery.DELIVERED, Delivery.FAILED},
    Delivery.DELIVERED: {Delivery.READ, Delivery.FAILED},
    Delivery.READ: set(),
    Delivery.FAILED: set(),
}


@dataclass
class MessageRecord:
    message_id: str
    channel: str
    booking_ref: str
    sent_at: datetime
    state: Delivery = Delivery.SENT
    history: list[tuple[Delivery, datetime]] = field(default_factory=list)


class DeliveryTracker:
    def __init__(self) -> None:
        self._messages: dict[str, MessageRecord] = {}

    def register(self, message_id: str, *, channel: str,
                 booking_ref: str, sent_at: datetime) -> MessageRecord:
        if not message_id:
            raise ReceiptError("message_id required")
        if message_id in self._messages:
            raise ReceiptError(f"duplicate message {message_id!r}")
        rec = MessageRecord(message_id, channel, booking_ref, sent_at,
                            history=[(Delivery.SENT, sent_at)])
        self._messages[message_id] = rec
        return rec

    def record_receipt(self, message_id: str, status: str,
                       at: datetime) -> MessageRecord:
        rec = self._messages.get(message_id)
        if rec is None:
            raise ReceiptError(
                f"receipt for unknown message {message_id!r} — refusing "
                "to fabricate a record")
        new = Delivery(status)
        if new not in _ALLOWED[rec.state]:
            raise ReceiptError(
                f"illegal transition {rec.state.value} → {new.value} "
                f"for {message_id!r}")
        rec.state = new
        rec.history.append((new, at))
        return rec

    def report(self, *, now: datetime,
               stale_minutes: int = 60) -> dict:
        counts = {s.value: 0 for s in Delivery}
        follow_up = []
        for rec in self._messages.values():
            counts[rec.state.value] += 1
            if rec.state == Delivery.SENT and \
                    now - rec.sent_at > timedelta(minutes=stale_minutes):
                follow_up.append({
                    "message_id": rec.message_id,
                    "channel": rec.channel,
                    "booking_ref": rec.booking_ref,
                    "sent_at": rec.sent_at.isoformat(),
                    "indication": "no delivery receipt — retry or contact "
                                  "via fallback channel",
                })
        return {"counts": counts,
                "follow_up": sorted(follow_up,
                                    key=lambda f: f["message_id"])}
