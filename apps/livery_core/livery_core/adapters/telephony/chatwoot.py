"""Chatwoot unified omnichannel adapter (Stage AX).

Chatwoot sits above the underlying WhatsApp provider (Meta Cloud API) and
adds email, SMS, and future channels into a single agent inbox. This module
is the transport that talks to the Chatwoot platform API — contact upsert,
conversation lifecycle, message post, and inbound webhook normalisation.

Honesty rules:
- no base_url / account_id / api_token configured → ChatwootNotConfigured,
  never a silent no-op that looks like delivery
- send returns the Chatwoot message id; actual delivery to the rider is
  only claimed when the downstream provider confirms it
- webhook verification uses an optional shared-secret token (URL query or
  header). Chatwoot itself does NOT sign webhooks — when the token is unset
  we mark events ``verified: false`` honestly rather than claiming verification
- unknown / malformed payloads → honest errors, never guessed
"""
from __future__ import annotations

import hashlib
import hmac
import json
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

from .notify import Channel, NotificationRequest

CHATWOOT_API_VERSION = "api/v1"


class ChatwootNotConfigured(RuntimeError):
    pass


class ChatwootWebhookError(ValueError):
    pass


@dataclass(frozen=True)
class SendResult:
    message_id: str
    status: str = "accepted"          # accepted by Chatwoot; NOT yet delivered


@dataclass(frozen=True)
class ContactResult:
    contact_id: str
    created: bool                     # True on first create, False on update


@dataclass(frozen=True)
class ConversationResult:
    conversation_id: str
    status: str                       # open | resolved | pending
    assignee_id: Optional[int] = None


@dataclass(frozen=True)
class InboundEvent:
    event_type: str                   # message_created | conversation_created |
                                      # conversation_status_changed
    tenant: str
    conversation_id: str
    contact_id: str
    inbox_id: str
    channel: str                      # whatsapp | email | sms | …
    direction: str                    # incoming | outgoing
    content: str
    sender_name: Optional[str] = None
    sender_phone: Optional[str] = None
    sender_email: Optional[str] = None
    booking_ref: Optional[str] = None
    verified: bool = False
    provider_message_id: Optional[str] = None


def _urllib_request(method: str, url: str, headers: dict, body: Optional[dict]) -> dict:
    data = json.dumps(body).encode() if body else None
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json", **headers},
        method=method)
    with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310
        raw = resp.read()
        return json.loads(raw) if raw else {}


class ChatwootClient:
    """Chatwoot platform API client. `transport` is injectable for tests."""

    def __init__(
        self,
        *,
        base_url: Optional[str],
        account_id: Optional[str],
        api_access_token: Optional[str],
        inbox_ids: Optional[dict] = None,       # {"whatsapp": "1", "email": "2", …}
        transport: Optional[Callable] = None,
    ):
        self._base = (base_url or "").rstrip("/")
        self._account = account_id
        self._token = api_access_token
        self._inboxes = inbox_ids if inbox_ids is not None else {}
        self._request = transport or _urllib_request

    def _require_conf(self):
        if not self._base or not self._account or not self._token:
            raise ChatwootNotConfigured(
                "chatwoot base_url / account_id / api_access_token unset — "
                "refusing to pretend a message was sent")

    def _url(self, path: str) -> str:
        return f"{self._base}/{CHATWOOT_API_VERSION}/accounts/{self._account}/{path.lstrip('/')}"

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._token}"}

    # ------------------------------------------------------------------
    # Contacts
    # ------------------------------------------------------------------

    def upsert_contact(
        self,
        identifier: str,                       # E.164 phone or email
        name: str,
        tenant: str,
        email: Optional[str] = None,
        phone_number: Optional[str] = None,
    ) -> ContactResult:
        """Create-or-update a Chatwoot contact. identifier = E.164 phone
        or email (the stable lookup key). Tenancy is recorded as a custom
        attribute; cross-tenant lookup is refused."""
        self._require_conf()

        # Search first to decide create vs update
        search_resp = self._request(
            "GET",
            self._url(f"/contacts/search?q={identifier}"),
            self._headers(),
            None,
        )
        contacts = search_resp.get("payload", []) if isinstance(search_resp, dict) else []
        existing = None
        for c in contacts:
            attrs = c.get("custom_attributes", {})
            c_tenant = attrs.get("tenant", "")
            if c_tenant and c_tenant != tenant:
                # cross-tenant collision — refuse to overwrite
                raise ChatwootWebhookError(
                    f"contact {identifier} belongs to tenant {c_tenant!r}; "
                    f"refusing cross-tenant upsert for {tenant!r}")
            existing = c
            break

        payload = {
            "name": name,
            "phone_number": phone_number or (identifier if "@" not in identifier else ""),
            "email": email or (identifier if "@" in identifier else ""),
            "custom_attributes": {"tenant": tenant},
        }

        if existing:
            cid = existing["id"]
            self._request(
                "PUT",
                self._url(f"/contacts/{cid}"),
                self._headers(),
                payload,
            )
            return ContactResult(contact_id=str(cid), created=False)

        resp = self._request(
            "POST",
            self._url("/contacts"),
            self._headers(),
            payload,
        )
        cid = resp.get("payload", {}).get("contact", {}).get("id") if isinstance(resp, dict) else None
        if cid is None:
            cid = resp.get("id") if isinstance(resp, dict) else None
        if cid is None:
            raise ChatwootWebhookError(f"contact create failed: {resp!r}")
        return ContactResult(contact_id=str(cid), created=True)

    # ------------------------------------------------------------------
    # Conversations
    # ------------------------------------------------------------------

    def create_conversation(
        self,
        contact_id: str,
        inbox_id: str,
        tenant: str,
        status: str = "open",
    ) -> ConversationResult:
        """Start a new conversation in the given inbox."""
        self._require_conf()
        resp = self._request(
            "POST",
            self._url("/conversations"),
            self._headers(),
            {
                "inbox_id": inbox_id,
                "contact_id": contact_id,
                "status": status,
                "custom_attributes": {"tenant": tenant},
            },
        )
        conv = resp.get("payload", {}) if isinstance(resp, dict) else {}
        if not conv:
            conv = resp
        return ConversationResult(
            conversation_id=str(conv.get("id", "")),
            status=conv.get("status", status),
            assignee_id=conv.get("assignee_id"),
        )

    def get_conversation(self, conversation_id: str) -> ConversationResult:
        """Fetch an existing conversation."""
        self._require_conf()
        resp = self._request(
            "GET",
            self._url(f"/conversations/{conversation_id}"),
            self._headers(),
            None,
        )
        conv = resp.get("payload", {}) if isinstance(resp, dict) else resp
        return ConversationResult(
            conversation_id=str(conv.get("id", conversation_id)),
            status=conv.get("status", "unknown"),
            assignee_id=conv.get("assignee_id"),
        )

    def update_conversation_status(
        self, conversation_id: str, status: str,
    ) -> ConversationResult:
        """Toggle status (open / resolved / pending / snoozed)."""
        self._require_conf()
        resp = self._request(
            "POST",
            self._url(f"/conversations/{conversation_id}/toggle_status"),
            self._headers(),
            {"status": status},
        )
        conv = resp.get("payload", {}) if isinstance(resp, dict) else resp
        return ConversationResult(
            conversation_id=str(conv.get("id", conversation_id)),
            status=conv.get("status", status),
            assignee_id=conv.get("assignee_id"),
        )

    def assign_conversation(
        self, conversation_id: str, assignee_id: int,
    ) -> ConversationResult:
        """Assign to an agent."""
        self._require_conf()
        resp = self._request(
            "POST",
            self._url(f"/conversations/{conversation_id}/assignments"),
            self._headers(),
            {"assignee_id": assignee_id},
        )
        conv = resp.get("payload", {}) if isinstance(resp, dict) else resp
        return ConversationResult(
            conversation_id=str(conv.get("id", conversation_id)),
            status=conv.get("status", "unknown"),
            assignee_id=conv.get("assignee_id", assignee_id),
        )

    # ------------------------------------------------------------------
    # Messages
    # ------------------------------------------------------------------

    def send_message(
        self,
        conversation_id: str,
        content: str,
        message_type: str = "outgoing",
        private: bool = False,
    ) -> SendResult:
        """Post a message to a conversation. Returns the Chatwoot message id."""
        self._require_conf()
        resp = self._request(
            "POST",
            self._url(f"/conversations/{conversation_id}/messages"),
            self._headers(),
            {
                "content": content,
                "message_type": message_type,
                "private": private,
            },
        )
        msg = resp.get("payload", {}) if isinstance(resp, dict) else resp
        mid = msg.get("id") if isinstance(msg, dict) else None
        if mid is None:
            mid = resp.get("id") if isinstance(resp, dict) else None
        if mid is None:
            raise ChatwootWebhookError(f"message post failed: {resp!r}")
        return SendResult(message_id=str(mid), status="accepted")

    # ------------------------------------------------------------------
    # Inbox routing helper
    # ------------------------------------------------------------------

    def inbox_for_channel(self, channel: Channel) -> Optional[str]:
        return self._inboxes.get(channel.value)


# ---------------------------------------------------------------------------
# Identity mapping helpers
# ---------------------------------------------------------------------------

def contact_attrs_from_entity(
    entity_type: str,                       # passenger | driver | corporate
    entity_id: str,
    name: str,
    phone: Optional[str] = None,
    email: Optional[str] = None,
    tenant: str = "",
) -> dict:
    """Build Chatwoot contact payload from a LiveryOS entity."""
    identifier = phone or email or entity_id
    return {
        "identifier": identifier,
        "name": name,
        "phone_number": phone,
        "email": email,
        "tenant": tenant,
        "entity_type": entity_type,
        "entity_id": entity_id,
    }


# ---------------------------------------------------------------------------
# Channel → inbox routing (honours notify.py policy)
# ---------------------------------------------------------------------------

def route_via_chatwoot(
    notification_request: NotificationRequest,
    client: ChatwootClient,
) -> str:
    """Return the inbox id for a notification request, or raise if the
    required inbox is not configured."""
    inbox = client.inbox_for_channel(notification_request.channel)
    if inbox is None:
        raise ChatwootNotConfigured(
            f"no inbox configured for channel {notification_request.channel.value!r}")
    return inbox


# ---------------------------------------------------------------------------
# Webhook normalisation
# ---------------------------------------------------------------------------

def _extract_booking_ref(text: str) -> Optional[str]:
    """Best-effort booking ref extraction from message text."""
    if not text:
        return None
    # Look for Ref SO-XXXX or Ref XXX patterns
    import re  # noqa: PLC0415 — local, only called on webhook path
    m = re.search(r"Ref\s+([A-Z0-9\-]+)", text)
    if m:
        return m.group(1)
    m = re.search(r"#([A-Z0-9\-]+)", text)
    if m:
        return m.group(1)
    return None


def _parse_sender(message: dict) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """(name, phone, email) from a Chatwoot message sender."""
    sender = message.get("sender", {})
    if not isinstance(sender, dict):
        return None, None, None
    return (
        sender.get("name") or None,
        sender.get("phone_number") or None,
        sender.get("email") or None,
    )


def verify_webhook_token(
    raw_body: bytes,
    token_header: Optional[str],
    token_query: Optional[str],
    shared_secret: Optional[str],
) -> bool:
    """Verify an optional shared-secret token.

    Chatwoot itself does NOT sign webhooks natively. Deployments can
    configure a shared secret that is sent as a custom header or query
    parameter. When the secret is unset we honestly return False.
    When set, we require constant-time equality against the provided token.
    """
    if not shared_secret:
        return False
    provided = (token_header or token_query or "").strip()
    if not provided:
        return False
    expected = hmac.new(shared_secret.encode(), raw_body,
                        hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, provided)


def normalize_inbound(payload: dict, *, tenant: str = "",
                      shared_secret: Optional[str] = None,
                      token_header: Optional[str] = None,
                      token_query: Optional[str] = None,
                      raw_body: bytes = b"") -> InboundEvent:
    """Normalise a Chatwoot webhook payload into a canonical InboundEvent.

    Supports:
      - message_created (incoming + outgoing)
      - conversation_created
      - conversation_status_changed

    Raises ChatwootWebhookError for unknown or malformed payloads.
    """
    if not isinstance(payload, dict):
        raise ChatwootWebhookError("payload is not an object")

    event_type = payload.get("event", "")
    if "data" not in payload:
        raise ChatwootWebhookError("missing data object")
    data = payload["data"]
    if not isinstance(data, dict):
        raise ChatwootWebhookError("missing data object")

    verified = verify_webhook_token(
        raw_body, token_header, token_query, shared_secret)

    conversation = data.get("conversation", {})
    if not isinstance(conversation, dict):
        conversation = {}

    conv_id = str(conversation.get("id", ""))
    inbox_id = str(conversation.get("inbox_id", ""))
    contact = conversation.get("contact", {}) or {}
    contact_id = str(contact.get("id", "")) if isinstance(contact, dict) else ""

    # channel inference from inbox (best effort)
    channel = "unknown"
    if inbox_id:
        # A real deployment would map inbox_id → channel via config.
        # We label honestly when we cannot tell.
        channel = "unknown"

    if event_type == "message_created":
        message = data.get("message", {})
        if not isinstance(message, dict):
            raise ChatwootWebhookError("message_created without message object")
        msg_type = message.get("message_type", 0)
        direction = "incoming" if msg_type == 0 else "outgoing"
        content = message.get("content", "")
        sender_name, sender_phone, sender_email = _parse_sender(message)
        booking_ref = _extract_booking_ref(content)
        return InboundEvent(
            event_type=event_type,
            tenant=tenant or contact.get("custom_attributes", {}).get("tenant", ""),
            conversation_id=conv_id,
            contact_id=contact_id,
            inbox_id=inbox_id,
            channel=channel,
            direction=direction,
            content=content,
            sender_name=sender_name,
            sender_phone=sender_phone,
            sender_email=sender_email,
            booking_ref=booking_ref,
            verified=verified,
            provider_message_id=str(message.get("id", "")),
        )

    if event_type == "conversation_created":
        return InboundEvent(
            event_type=event_type,
            tenant=tenant or contact.get("custom_attributes", {}).get("tenant", ""),
            conversation_id=conv_id,
            contact_id=contact_id,
            inbox_id=inbox_id,
            channel=channel,
            direction="incoming",
            content="",
            sender_name=contact.get("name") if isinstance(contact, dict) else None,
            sender_phone=contact.get("phone_number") if isinstance(contact, dict) else None,
            sender_email=contact.get("email") if isinstance(contact, dict) else None,
            verified=verified,
        )

    if event_type == "conversation_status_changed":
        return InboundEvent(
            event_type=event_type,
            tenant=tenant or contact.get("custom_attributes", {}).get("tenant", ""),
            conversation_id=conv_id,
            contact_id=contact_id,
            inbox_id=inbox_id,
            channel=channel,
            direction="system",
            content=data.get("status", ""),
            verified=verified,
        )

    raise ChatwootWebhookError(f"unhandled webhook event type: {event_type!r}")
