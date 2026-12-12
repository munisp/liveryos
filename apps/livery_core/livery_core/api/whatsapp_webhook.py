"""WhatsApp inbound webhook endpoint (Stage AX).

POST /api/method/livery_core.api.whatsapp_webhook.inbound
GET  /api/method/livery_core.api.whatsapp_webhook.inbound   (hub.challenge)

Routes Meta Cloud API delivery receipts and passenger replies into the
LiveryOS operational record.

Honest rules:
- unconfigured (app_secret / verify_token missing) → WhatsAppNotConfigured,
  never fake processing
- signature (X-Hub-Signature-256) verified BEFORE any payload parsing;
  mismatch → WhatsAppSignatureError (refused, never processed)
- status updates written to matching Livery Notification records;
  "failed" triggers fallback event per channel policy
- inbound messages emitted as outbox events for the support queue
- framework-free core; frappe imported inside the wrapper only
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Optional

from ..adapters import events
from ..adapters.telephony.whatsapp import (
    WhatsAppNotConfigured,
    WhatsAppSignatureError,
    parse_inbound,
    verify_webhook_signature,
)

NOTIFICATION_DOCTYPE = "Livery Notification"


def _import_frappe(fr):
    if fr is not None:
        return fr
    from ..bench_compat import bench  # noqa: PLC0415 — bench only
    return bench()


def _whitelist(fn, methods=("POST",)):
    try:
        import frappe  # noqa: PLC0415
        return frappe.whitelist(methods=list(methods))(fn)
    except ImportError:
        return fn


def _require_conf(fr):
    secret = (fr.conf.get("whatsapp_app_secret") or "").strip()
    token = (fr.conf.get("whatsapp_verify_token") or "").strip()
    if not secret or not token:
        raise WhatsAppNotConfigured(
            "whatsapp_app_secret / whatsapp_verify_token unset — "
            "refusing to process webhooks")
    return secret, token


def _find_notification(fr, message_id: str):
    rows = fr.get_all(NOTIFICATION_DOCTYPE,
                      filters={"provider_message_id": message_id},
                      pluck="name", limit=1)
    return fr.get_doc(NOTIFICATION_DOCTYPE, rows[0]) if rows else None


def _emit_event(fr, event):
    """Emit to outbox; honest degrade to log if outbox is not wired."""
    try:
        from ..adapters.frappe_outbox import emit
        emit(event, fr=fr)
    except Exception as e:
        fr.logger("livery.whatsapp").error(
            {"outbox_emit_failed": str(e), "event_type": event.type})


def _route_status(fr, st):
    notif = _find_notification(fr, st.message_id)
    if notif is not None:
        notif.delivery_status = st.status
        if st.error:
            notif.error_payload = st.error
        notif.save(ignore_permissions=True)

    if st.status == "failed":
        _trigger_fallback(fr, st, notif)


def _trigger_fallback(fr, st, notif):
    tenant = getattr(notif, "tenant", "default") if notif else "default"
    booking_ref = getattr(notif, "booking_ref", "") if notif else ""
    ride_id = getattr(notif, "ride_id", "") if notif else ""
    market = getattr(notif, "market", "") if notif else ""
    ev = events.Event(
        type="notification.whatsapp_failed",
        tenant=tenant,
        occurred_at=datetime.now(timezone.utc),
        payload={
            "message_id": st.message_id,
            "ride_id": ride_id,
            "booking_ref": booking_ref,
            "market": market,
            "fallback_channel": "sms",
            "error": st.error,
        },
    )
    _emit_event(fr, ev)


def _route_inbound(fr, msg):
    ev = events.Event(
        type="concierge.inbound_whatsapp",
        tenant="default",
        occurred_at=datetime.now(timezone.utc),
        payload={
            "channel": "whatsapp",
            "from_number": msg.from_number,
            "text": msg.text,
            "message_id": msg.message_id,
            "timestamp": msg.timestamp,
        },
    )
    _emit_event(fr, ev)


def handle_get(verify_token: str, mode: str, token: str,
               challenge: str) -> dict:
    """Meta webhook verification GET."""
    if mode == "subscribe" and token == verify_token:
        return {"challenge": challenge}
    raise WhatsAppSignatureError("verification token mismatch")


def handle_post(fr, secret: str, raw_body: bytes,
                signature: str) -> dict:
    """Process a signed webhook payload."""
    # Verify signature BEFORE parsing — invalid → refused, never processed
    verify_webhook_signature(raw_body, signature, secret)
    payload = json.loads(raw_body)
    statuses, messages = parse_inbound(payload)

    for st in statuses:
        _route_status(fr, st)
    for msg in messages:
        _route_inbound(fr, msg)

    return {"processed": {"statuses": len(statuses),
                          "messages": len(messages)}}


@_whitelist
def inbound(*, fr=None) -> dict:
    """Bench entry point. Reads request from frappe.request."""
    fr = _import_frappe(fr)
    secret, verify_token = _require_conf(fr)

    if hasattr(fr, "request") and fr.request is not None:
        method = getattr(fr.request, "method", "POST")
        if method == "GET":
            params = dict(fr.request.args)
            return handle_get(
                verify_token,
                params.get("hub.mode", ""),
                params.get("hub.verify_token", ""),
                params.get("hub.challenge", ""),
            )
        raw_body = fr.request.get_data()
        sig = fr.request.headers.get("X-Hub-Signature-256", "")
        return handle_post(fr, secret, raw_body, sig)

    raise ValueError("inbound called without request context")
