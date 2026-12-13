"""Bench event outbox — the "Livery Event Outbox" DocType bridge (Phase AM).

Replaces the Phase-2 honest degrade (events only logged) with the real
guarantee: bench-side producers (booking_events, billing_events, …) APPEND
one outbox row per event; a scheduled dispatcher drains it to subscribers
with the SAME discipline as the standalone bridge outbox — at-least-once,
exponential backoff (1s→300s cap), dead-letter after 8 attempts, loud on
dead-letter. Subscribers dedupe on event_id (already in the envelope).

Framework-free core: every function takes the frappe module (or a fake)
as a parameter, so the entire bench path is pytest-able without a bench —
that is how this layer goes from "never executed" to "proven".

Site config (fail-closed: unset = events queue but nothing pretends to
deliver; the log says so):
    livery_ce_webhook_url   subscriber endpoint (CE /webhooks/liveryos)
    livery_webhook_secret   HMAC shared secret
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from .outbox import (DEFAULT_MAX_ATTEMPTS, DeliveryError, OutboxRow, ce_skip_reason,
                     backoff_seconds, dispatch_batch, webhook_deliver)

OUTBOX_DOCTYPE = "Livery Event Outbox"
STATUS_PENDING = "Pending"
STATUS_PUBLISHED = "Published"
STATUS_DEAD = "Dead"
STATUS_SKIPPED = "Skipped"   # never for Concierge (see outbox.ce_skip_reason)


class OutboxNotWired(RuntimeError):
    """Subscriber URL/secret unset — refuse to pretend delivery happened."""


def _import_frappe(fr):
    if fr is not None:
        return fr
    from ..bench_compat import bench  # noqa: PLC0415 — bench only
    return bench()


# --- produce ---------------------------------------------------------------

def emit(event, *, fr=None) -> str:
    """Append one outbox row for a catalog Event. Returns event_id.
    Idempotent by schema: event_id is the DocType name (unique) — a
    producer retry hits a duplicate-key error, never a duplicate row."""
    fr = _import_frappe(fr)
    doc = fr.get_doc({
        "doctype": OUTBOX_DOCTYPE,
        "event_id": event.event_id,
        "type": event.type,
        "tenant": event.tenant,
        "payload": json.dumps(event.payload),
        "occurred_at": event.occurred_at.strftime("%Y-%m-%d %H:%M:%S"),
        "status": STATUS_PENDING,
        "attempts": 0,
        "next_attempt_at": None,
    })
    doc.insert(ignore_permissions=True)
    fr.logger("livery.events").info(
        {"outbox": "queued", "event_id": event.event_id, "type": event.type})
    return event.event_id


# --- drain -----------------------------------------------------------------

def _doc_to_row(doc) -> OutboxRow:
    # Stored as naive UTC (emit writes UTC). The bench hands DB values back
    # as naive datetimes: tag them UTC too, or occurred_at goes out without
    # a zone and CE (RFC 3339 only) rejects every event.
    def dt(v):
        if v is None:
            return v
        if not isinstance(v, datetime):
            v = datetime.fromisoformat(str(v))
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    row = OutboxRow(
        event_id=doc.event_id, type=doc.type, tenant=doc.tenant,
        payload=json.loads(doc.payload), occurred_at=dt(doc.occurred_at),
        attempts=int(getattr(doc, "attempts", 0) or 0),
        last_error=getattr(doc, "last_error", None),
        published_at=dt(getattr(doc, "published_at", None)),
        dead_lettered_at=dt(getattr(doc, "dead_lettered_at", None)))
    return row


def _write_back(doc, row: OutboxRow, now: datetime) -> None:
    doc.attempts = row.attempts
    doc.last_error = row.last_error
    if row.published_at is not None:
        doc.status = STATUS_PUBLISHED
        doc.published_at = row.published_at.strftime("%Y-%m-%d %H:%M:%S")
    elif row.dead_lettered_at is not None:
        doc.status = STATUS_DEAD
        doc.dead_lettered_at = row.dead_lettered_at.strftime("%Y-%m-%d %H:%M:%S")
    else:
        doc.status = STATUS_PENDING
        doc.next_attempt_at = (now + timedelta(
            seconds=backoff_seconds(row.attempts))).strftime(
                "%Y-%m-%d %H:%M:%S")
    doc.save(ignore_permissions=True)


def build_deliver(*, fr=None) -> Callable[[OutboxRow], None]:
    """Real webhook deliver from site config — fail-closed when unset."""
    fr = _import_frappe(fr)
    url = (fr.conf.get("livery_ce_webhook_url") or "").strip()
    secret = (fr.conf.get("livery_webhook_secret") or "").strip()
    if not url or not secret:
        raise OutboxNotWired(
            "livery_ce_webhook_url / livery_webhook_secret unset in site "
            "config — events stay queued, nothing pretends delivery")
    return webhook_deliver(url, secret)


def dispatch_pending(*, deliver: Optional[Callable] = None, limit: int = 50,
                     now: Optional[datetime] = None, fr=None) -> dict:
    """Scheduler target (hooks.py cron). One drain cycle:
    due pending rows -> dispatch_batch (backoff + dead-letter rules) ->
    row state written back to the DocType. Returns the summary dict."""
    fr = _import_frappe(fr)
    now = now or datetime.now(timezone.utc)
    if deliver is None:
        deliver = build_deliver(fr=fr)
    names = fr.get_all(OUTBOX_DOCTYPE,
                       filters={"status": STATUS_PENDING,
                                "next_attempt_at": ["in", [None, ""]],
                                },
                       pluck="name", limit=limit)
    # rows whose backoff has matured
    names += fr.get_all(OUTBOX_DOCTYPE,
                        filters={"status": STATUS_PENDING,
                                 "next_attempt_at": ["<=", now.strftime(
                                     "%Y-%m-%d %H:%M:%S")],
                                 },
                        pluck="name", limit=limit)
    docs, rows, skipped = [], [], 0
    for n in dict.fromkeys(names):
        doc = fr.get_doc(OUTBOX_DOCTYPE, n)
        row = _doc_to_row(doc)
        reason = ce_skip_reason(row)
        if reason:
            doc.status = STATUS_SKIPPED
            doc.last_error = reason
            doc.save(ignore_permissions=True)
            skipped += 1
            continue
        docs.append(doc); rows.append(row)
    summary = dispatch_batch(rows, deliver, now=now)
    for doc, row in zip(docs, rows):
        _write_back(doc, row, now)
    if summary.dead_lettered:
        fr.logger("livery.events").error(
            {"outbox": "DEAD-LETTERED", "count": summary.dead_lettered,
             "action": "operator must reconcile — see Livery Event Outbox "
                       "list filtered status=Dead"})
    return {"delivered": summary.delivered,
            "failed_retryable": summary.failed_retryable,
            "dead_lettered": summary.dead_lettered,
            "skipped": skipped}


def requeue_dead(event_id: str, *, fr=None) -> bool:
    """Operator action (console or scheduled reconciliation): reset a dead
    letter to Pending. Returns False when the id is not dead — loud, not
    a silent no-op."""
    fr = _import_frappe(fr)
    doc = fr.get_doc(OUTBOX_DOCTYPE, event_id)
    if doc is None or doc.status != STATUS_DEAD:
        return False
    doc.status = STATUS_PENDING
    doc.attempts = 0
    doc.last_error = None
    doc.dead_lettered_at = None
    doc.next_attempt_at = None
    doc.save(ignore_permissions=True)
    fr.logger("livery.events").info({"outbox": "requeued",
                                     "event_id": event_id})
    return True


def stats(*, fr=None) -> dict:
    fr = _import_frappe(fr)
    count = lambda status: len(fr.get_all(  # noqa: E731
        OUTBOX_DOCTYPE, filters={"status": status}, pluck="name"))
    return {"pending": count(STATUS_PENDING),
            "published": count(STATUS_PUBLISHED),
            "dead": count(STATUS_DEAD)}
