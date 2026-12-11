"""WhatsApp Business Cloud API adapter (Meta).

The compose/policy layer (notify.py) decides WHAT to send and in which
channel order; THIS module is the transport that actually delivers over
WhatsApp — plus the inbound webhook that receives delivery receipts and
passenger replies (the jev intake channel "whatsapp" feeds on these).

Honesty rules:
- no access token configured → WhatsAppNotConfigured, never a silent
  no-op that looks like delivery
- send returns the provider message id; delivery is only CLAIMED when a
  status webhook says so (sent/delivered/read are distinct, failures are
  surfaced with the provider's error payload)
- webhook signature (X-Hub-Signature-256, HMAC over the RAW body) is
  verified before ANY parsing — an unverified payload is rejected, never
  processed
"""
from __future__ import annotations

import hashlib
import hmac
import json
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

GRAPH_BASE = "https://graph.facebook.com/v21.0"


class WhatsAppNotConfigured(RuntimeError):
    pass


class WhatsAppSignatureError(RuntimeError):
    pass


@dataclass(frozen=True)
class SendResult:
    message_id: str
    status: str = "accepted"   # accepted by Meta; NOT yet delivered


@dataclass(frozen=True)
class StatusUpdate:
    message_id: str
    status: str                # sent | delivered | read | failed
    error: Optional[str] = None


@dataclass(frozen=True)
class InboundMessage:
    from_number: str
    text: str
    message_id: str
    timestamp: str


def _urllib_post(url: str, headers: dict, body: dict) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **headers},
        method="POST")
    with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310
        return json.loads(resp.read())


class WhatsAppClient:
    """Meta Cloud API transport. `transport` is injectable for tests."""

    def __init__(self, *, phone_number_id: Optional[str],
                 access_token: Optional[str],
                 transport: Optional[Callable] = None):
        self._pnid = phone_number_id
        self._token = access_token
        self._post = transport or _urllib_post

    def _require_conf(self):
        if not self._pnid or not self._token:
            raise WhatsAppNotConfigured(
                "whatsapp_phone_number_id / whatsapp_access_token unset — "
                "refusing to pretend a message was sent")

    def send_text(self, to: str, body: str) -> SendResult:
        """Free-form text — only valid inside the 24h service window
        (e.g. replying to a passenger message). Outside the window Meta
        rejects it; the caller should use send_template instead."""
        self._require_conf()
        resp = self._post(
            f"{GRAPH_BASE}/{self._pnid}/messages",
            {"Authorization": f"Bearer {self._token}"},
            {"messaging_product": "whatsapp", "to": to, "type": "text",
             "text": {"body": body}})
        return SendResult(message_id=resp["messages"][0]["id"])

    def send_template(self, to: str, template: str, body_text: str,
                      language: str = "en") -> SendResult:
        """Template message — the only way to INITIATE to a rider. Our
        templates carry the rendered body as a single {{1}} parameter so
        copy stays governed by notify.py's template table, not free-form."""
        self._require_conf()
        resp = self._post(
            f"{GRAPH_BASE}/{self._pnid}/messages",
            {"Authorization": f"Bearer {self._token}"},
            {"messaging_product": "whatsapp", "to": to,
             "type": "template",
             "template": {
                 "name": template,
                 "language": {"code": language},
                 "components": [{
                     "type": "body",
                     "parameters": [{"type": "text", "text": body_text}],
                 }]}})
        return SendResult(message_id=resp["messages"][0]["id"])


def verify_webhook_signature(raw_body: bytes, signature_header: str,
                             app_secret: str) -> None:
    """X-Hub-Signature-256 = 'sha256=' + HMAC_SHA256(app_secret, raw body).
    Constant-time compare; anything else is rejected BEFORE parsing."""
    if not signature_header.startswith("sha256="):
        raise WhatsAppSignatureError("missing sha256= prefix")
    expected = hmac.new(app_secret.encode(), raw_body,
                        hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature_header[7:]):
        raise WhatsAppSignatureError("signature mismatch — payload rejected")


def parse_inbound(payload: dict) -> tuple[list[StatusUpdate], list[InboundMessage]]:
    """Split a webhook payload into delivery status updates and passenger
    messages. Unknown entry shapes are skipped, never guessed."""
    statuses: list[StatusUpdate] = []
    messages: list[InboundMessage] = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for st in value.get("statuses", []):
                err = None
                if st.get("errors"):
                    err = json.dumps(st["errors"])
                statuses.append(StatusUpdate(
                    message_id=st.get("id", ""),
                    status=st.get("status", "unknown"),
                    error=err))
            for msg in value.get("messages", []):
                if msg.get("type") != "text":
                    continue        # media/location: skipped honestly
                messages.append(InboundMessage(
                    from_number=msg.get("from", ""),
                    text=msg.get("text", {}).get("body", ""),
                    message_id=msg.get("id", ""),
                    timestamp=msg.get("timestamp", "")))
    return statuses, messages
