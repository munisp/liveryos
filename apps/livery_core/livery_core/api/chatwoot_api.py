"""Chatwoot inbound webhook endpoint (Stage AX).

POST /api/method/livery_core.api.chatwoot_api.inbound

Routes Chatwoot webhook events (message_created, conversation_created,
conversation_status_changed) into the LiveryOS operational record:
- incoming messages → outbox event for the support queue
- conversation status changes → comms record update
- booking refs found in message text → linked to rides

Honest rules:
- unconfigured (chatwoot_api_token missing) → ChatwootNotConfigured
- optional shared-secret token verification; when unset events are
  marked verified:false honestly rather than claiming verification
- unknown payloads → ChatwootWebhookError, never silently swallowed
- when no store is wired, the endpoint returns an honest unwired response
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Optional

from ..adapters import events
from ..adapters.telephony.chatwoot import (
    ChatwootNotConfigured,
    ChatwootWebhookError,
    normalize_inbound,
)

NOTIFICATION_DOCTYPE = "Livery Notification"
COMMS_DOCTYPE = "Livery Communication"


def _import_frappe(fr):
    if fr is not None:
        return fr
    from ..bench_compat import bench  # noqa: PLC0415 — bench only
    return bench()


def _whitelist_post(fn):
    """Decorator: @frappe.whitelist(methods=['POST']) on bench, plain in pytest."""
    try:
        import frappe  # noqa: PLC0415
        return frappe.whitelist(methods=["POST"])(fn)
    except ImportError:
        return fn


def _require_conf(fr):
    token = (fr.conf.get("chatwoot_api_token") or "").strip()
    if not token:
        raise ChatwootNotConfigured(
            "chatwoot_api_token unset — refusing to process webhooks")
    return token


def _emit_event(fr, event):
    """Emit to outbox; honest degrade to log if outbox is not wired."""
    try:
        from ..adapters.frappe_outbox import emit
        emit(event, fr=fr)
    except Exception as e:
        fr.logger("livery.chatwoot").error(
            {"outbox_emit_failed": str(e), "event_type": event.type})


def _find_ride_by_booking_ref(fr, booking_ref: str):
    """Best-effort ride lookup by booking reference."""
    if not booking_ref:
        return None
    rows = fr.get_all("Livery Ride",
                      filters={"sales_order": booking_ref},
                      pluck="name", limit=1)
    if rows:
        return fr.get_doc("Livery Ride", rows[0])
    # fallback: livery_booking_id
    rows = fr.get_all("Livery Ride",
                      filters={"livery_booking_id": booking_ref},
                      pluck="name", limit=1)
    if rows:
        return fr.get_doc("Livery Ride", rows[0])
    return None


def _record_comms(fr, event: "InboundEvent") -> dict:
    """Persist a communication record for an inbound event."""
    key = f"{event.conversation_id}:{event.provider_message_id or 'system'}"
    existing = fr.get_doc(COMMS_DOCTYPE, key)
    if existing is not None:
        return {"comms_key": key, "created": False}
    fr.get_doc({
        "doctype": COMMS_DOCTYPE,
        "name": key,
        "comms_key": key,
        "tenant": event.tenant,
        "conversation_id": event.conversation_id,
        "contact_id": event.contact_id,
        "channel": event.channel,
        "direction": event.direction,
        "content": event.content,
        "sender_name": event.sender_name or "",
        "sender_phone": event.sender_phone or "",
        "sender_email": event.sender_email or "",
        "booking_ref": event.booking_ref or "",
        "verified": event.verified,
        "provider_message_id": event.provider_message_id or "",
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
    }).insert(ignore_permissions=True)
    return {"comms_key": key, "created": True}


def _route_message(fr, event):
    """Route an incoming message into the support/notify flow."""
    if event.direction != "incoming":
        return

    # Link to ride if booking ref appears in text
    ride = None
    if event.booking_ref:
        ride = _find_ride_by_booking_ref(fr, event.booking_ref)

    # Record comms
    comms_result = _record_comms(fr, event)

    # Emit outbox event for support queue
    ev = events.Event(
        type="concierge.inbound_chatwoot",
        tenant=event.tenant or "default",
        occurred_at=datetime.now(timezone.utc),
        payload={
            "channel": event.channel,
            "conversation_id": event.conversation_id,
            "contact_id": event.contact_id,
            "from_name": event.sender_name,
            "from_phone": event.sender_phone,
            "from_email": event.sender_email,
            "text": event.content,
            "booking_ref": event.booking_ref,
            "verified": event.verified,
            "ride_id": getattr(ride, "name", "") if ride else "",
        },
    )
    _emit_event(fr, ev)
    return comms_result


def _route_conversation_created(fr, event):
    """A new conversation started — record it for stats."""
    return _record_comms(fr, event)


def _route_status_changed(fr, event):
    """Conversation status changed — update the comms record."""
    key = f"{event.conversation_id}:system"
    existing = fr.get_doc(COMMS_DOCTYPE, key)
    if existing is not None:
        existing.content = event.content  # new status
        existing.save(ignore_permissions=True)
        return {"comms_key": key, "updated": True}
    return _record_comms(fr, event)


def handle_post(
    fr,
    payload: dict,
    *,
    shared_secret: Optional[str] = None,
    token_header: Optional[str] = None,
    token_query: Optional[str] = None,
    raw_body: bytes = b"",
) -> dict:
    """Process a Chatwoot webhook payload."""
    event = normalize_inbound(
        payload,
        shared_secret=shared_secret,
        token_header=token_header,
        token_query=token_query,
        raw_body=raw_body,
    )

    if event.event_type == "message_created":
        result = _route_message(fr, event)
    elif event.event_type == "conversation_created":
        result = _route_conversation_created(fr, event)
    elif event.event_type == "conversation_status_changed":
        result = _route_status_changed(fr, event)
    else:
        raise ChatwootWebhookError(f"unhandled event type {event.event_type!r}")

    out = {
        "processed": True,
        "event_type": event.event_type,
        "conversation_id": event.conversation_id,
        "verified": event.verified,
        **(result or {}),
    }
    if event.booking_ref:
        out["booking_ref"] = event.booking_ref
    return out


def conversation_stats(*, fr=None) -> dict:
    """Honest operator surface: conversation counts per tenant/channel.
    Returns empty stats when no store is wired — never fakes data."""
    fr = _import_frappe(fr)
    try:
        docs = fr.get_all(COMMS_DOCTYPE, filters={})
    except Exception:
        # DocType not yet created on bench — honest unwired
        return {"conversations": 0, "messages": 0, "wired": False}

    by_tenant: dict = {}
    by_channel: dict = {}
    for d in docs:
        t = getattr(d, "tenant", "unknown")
        c = getattr(d, "channel", "unknown")
        by_tenant[t] = by_tenant.get(t, 0) + 1
        by_channel[c] = by_channel.get(c, 0) + 1

    return {
        "conversations": len({d.conversation_id for d in docs}),
        "messages": len(docs),
        "by_tenant": by_tenant,
        "by_channel": by_channel,
        "wired": True,
    }


@_whitelist_post
def inbound(*, fr=None) -> dict:
    """Bench entry point. Reads request from frappe.request."""
    fr = _import_frappe(fr)
    _require_conf(fr)

    if hasattr(fr, "request") and fr.request is not None:
        raw_body = fr.request.get_data()
        payload = json.loads(raw_body)
        secret = (fr.conf.get("chatwoot_webhook_secret") or "").strip() or None
        token_header = fr.request.headers.get("X-Chatwoot-Signature", "") or None
        token_query = fr.request.args.get("token", "") if hasattr(fr.request, "args") else None
        return handle_post(
            fr, payload,
            shared_secret=secret,
            token_header=token_header,
            token_query=token_query,
            raw_body=raw_body,
        )

    raise ValueError("inbound called without request context")
