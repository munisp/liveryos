"""Phase AX — WhatsApp inbound webhook wiring (final stage).

Valid signature flows (status + inbound), invalid signature refused before
parse, hub.challenge verify, unconfigured honest error, failed-status triggers
fallback.
"""
import hashlib
import hmac
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_frappe  # noqa: E402
from livery_core.adapters.telephony.whatsapp import (  # noqa: E402
    WhatsAppNotConfigured, WhatsAppSignatureError)
from livery_core.api.whatsapp_webhook import (  # noqa: E402
    handle_get, handle_post, inbound, _require_conf)

SECRET = "test_app_secret"
VERIFY_TOKEN = "test_verify_token"
CONF = {"whatsapp_app_secret": SECRET, "whatsapp_verify_token": VERIFY_TOKEN}


def _fr():
    return fake_frappe.make_frappe(conf=CONF)


def _sig(body: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), body,
                                hashlib.sha256).hexdigest()


def _make_payload(statuses=None, messages=None):
    entry = {"changes": [{"value": {}}]}
    if statuses:
        entry["changes"][0]["value"]["statuses"] = statuses
    if messages:
        entry["changes"][0]["value"]["messages"] = messages
    return json.dumps({"entry": [entry]}).encode()


# --- hub.challenge -----------------------------------------------------------

def test_hub_challenge_verify_success():
    result = handle_get(VERIFY_TOKEN, "subscribe", VERIFY_TOKEN,
                        "1234567890")
    assert result == {"challenge": "1234567890"}


def test_hub_challenge_wrong_token_refused():
    with pytest.raises(WhatsAppSignatureError):
        handle_get(VERIFY_TOKEN, "subscribe", "wrong_token", "1234567890")


def test_hub_challenge_via_inbound_with_mock_request():
    fr = _fr()
    fr.request = type("request", (), {
        "method": "GET",
        "args": {
            "hub.mode": "subscribe",
            "hub.verify_token": VERIFY_TOKEN,
            "hub.challenge": "ch-42",
        },
        "get_data": lambda *a, **k: b"",
        "headers": {},
    })()
    result = inbound(fr=fr)
    assert result == {"challenge": "ch-42"}


# --- unconfigured ------------------------------------------------------------

def test_unconfigured_honest_error():
    fr = fake_frappe.make_frappe(conf={})
    with pytest.raises(WhatsAppNotConfigured):
        _require_conf(fr)


def test_inbound_unconfigured_raises():
    fr = fake_frappe.make_frappe(conf={})
    with pytest.raises(WhatsAppNotConfigured):
        _require_conf(fr)


# --- valid signature POST — status updates -----------------------------------

def test_status_delivered_routes_to_notification():
    fr = _fr()
    fr.get_doc({
        "doctype": "Livery Notification",
        "name": "NOTIF-1",
        "provider_message_id": "wamid.status1",
        "ride_id": "RIDE-1",
        "booking_ref": "SO-1",
        "tenant": "lisboa_prime",
        "channel": "whatsapp",
        "delivery_status": "queued",
        "market": "PT",
    }).insert()

    body = _make_payload(statuses=[{"id": "wamid.status1",
                                     "status": "delivered"}])
    result = handle_post(fr, SECRET, body, _sig(body))
    assert result["processed"]["statuses"] == 1
    assert result["processed"]["messages"] == 0

    notif = fr.get_doc("Livery Notification", "NOTIF-1")
    assert notif.delivery_status == "delivered"


def test_status_read_updates_notification():
    fr = _fr()
    fr.get_doc({
        "doctype": "Livery Notification",
        "name": "NOTIF-READ",
        "provider_message_id": "wamid.read1",
        "ride_id": "RIDE-3",
        "booking_ref": "SO-3",
        "tenant": "lagos_prime",
        "channel": "whatsapp",
        "delivery_status": "sent",
        "market": "NG",
    }).insert()

    body = _make_payload(statuses=[{"id": "wamid.read1",
                                     "status": "read"}])
    handle_post(fr, SECRET, body, _sig(body))
    notif = fr.get_doc("Livery Notification", "NOTIF-READ")
    assert notif.delivery_status == "read"


def test_status_update_unknown_message_id_is_honest_noop():
    fr = _fr()
    body = _make_payload(statuses=[{"id": "wamid.unknown",
                                     "status": "delivered"}])
    result = handle_post(fr, SECRET, body, _sig(body))
    assert result["processed"]["statuses"] == 1
    # no notification exists → no crash, just no update


# --- valid signature POST — inbound messages ---------------------------------

def test_inbound_message_emits_outbox_event():
    fr = _fr()
    body = _make_payload(messages=[{
        "from": "+2348012345678",
        "id": "wamid.inbound1",
        "timestamp": "1734000000",
        "type": "text",
        "text": {"body": "please add water"},
    }])
    result = handle_post(fr, SECRET, body, _sig(body))
    assert result["processed"]["messages"] == 1

    outbox = fr.get_all("Livery Event Outbox", filters={})
    assert len(outbox) == 1
    assert outbox[0].type == "concierge.inbound_whatsapp"
    payload = json.loads(outbox[0].payload)
    assert payload["text"] == "please add water"
    assert payload["from_number"] == "+2348012345678"


def test_inbound_non_text_skipped_honestly():
    fr = _fr()
    body = _make_payload(messages=[{
        "from": "+234801",
        "id": "wamid.img1",
        "timestamp": "1734000001",
        "type": "image",
    }])
    result = handle_post(fr, SECRET, body, _sig(body))
    assert result["processed"]["messages"] == 0
    outbox = fr.get_all("Livery Event Outbox", filters={})
    assert len(outbox) == 0


# --- invalid signature -------------------------------------------------------

def test_invalid_signature_refused_before_parse():
    fr = _fr()
    body = _make_payload(statuses=[{"id": "wamid.x",
                                     "status": "delivered"}])
    with pytest.raises(WhatsAppSignatureError):
        handle_post(fr, SECRET, body, "sha256=deadbeef")


def test_invalid_signature_prefix_refused():
    fr = _fr()
    body = _make_payload()
    with pytest.raises(WhatsAppSignatureError):
        handle_post(fr, SECRET, body, "md5=whatever")


def test_invalid_signature_no_crash_on_empty_body():
    fr = _fr()
    with pytest.raises(WhatsAppSignatureError):
        handle_post(fr, SECRET, b"", "sha256=deadbeef")


# --- failed status triggers fallback -----------------------------------------

def test_failed_status_triggers_fallback_event():
    fr = _fr()
    fr.get_doc({
        "doctype": "Livery Notification",
        "name": "NOTIF-FAIL",
        "provider_message_id": "wamid.fail1",
        "ride_id": "RIDE-2",
        "booking_ref": "SO-2",
        "tenant": "lagos_prime",
        "channel": "whatsapp",
        "delivery_status": "sent",
        "market": "NG",
    }).insert()

    body = _make_payload(statuses=[{
        "id": "wamid.fail1",
        "status": "failed",
        "errors": [{"code": 131047, "title": "User blocked"}],
    }])
    result = handle_post(fr, SECRET, body, _sig(body))
    assert result["processed"]["statuses"] == 1

    notif = fr.get_doc("Livery Notification", "NOTIF-FAIL")
    assert notif.delivery_status == "failed"
    assert "131047" in notif.error_payload

    outbox = fr.get_all("Livery Event Outbox", filters={})
    fallback = [o for o in outbox if o.type == "notification.whatsapp_failed"]
    assert len(fallback) == 1
    payload = json.loads(fallback[0].payload)
    assert payload["fallback_channel"] == "sms"
    assert payload["market"] == "NG"
    assert payload["ride_id"] == "RIDE-2"
    assert payload["booking_ref"] == "SO-2"


def test_failed_status_without_notification_still_emits_fallback():
    fr = _fr()
    body = _make_payload(statuses=[{
        "id": "wamid.orphan",
        "status": "failed",
        "errors": [{"code": 131026}],
    }])
    result = handle_post(fr, SECRET, body, _sig(body))
    assert result["processed"]["statuses"] == 1

    outbox = fr.get_all("Livery Event Outbox", filters={})
    fallback = [o for o in outbox if o.type == "notification.whatsapp_failed"]
    assert len(fallback) == 1
    payload = json.loads(fallback[0].payload)
    assert payload["fallback_channel"] == "sms"
    assert payload["ride_id"] == ""


# --- bench wrapper request context -------------------------------------------

def test_inbound_post_via_mock_request():
    fr = _fr()
    body = _make_payload(statuses=[{"id": "wamid.req1",
                                     "status": "delivered"}])
    fr.request = type("request", (), {
        "method": "POST",
        "args": {},
        "get_data": lambda *a, **k: body,
        "headers": {"X-Hub-Signature-256": _sig(body)},
    })()
    result = inbound(fr=fr)
    assert result["processed"]["statuses"] == 1


def test_inbound_without_request_context_raises():
    fr = _fr()
    with pytest.raises(ValueError, match="request context"):
        inbound(fr=fr)


# =============================================================================
# Chatwoot adapter (Stage AX unified omnichannel)
# =============================================================================

from livery_core.adapters.telephony.chatwoot import (  # noqa: E402
    ChatwootClient, ChatwootNotConfigured, ChatwootWebhookError,
    ContactResult, ConversationResult, SendResult, InboundEvent,
    contact_attrs_from_entity, route_via_chatwoot,
    normalize_inbound, verify_webhook_token,
)
from livery_core.adapters.telephony.notify import (
    Channel, NotificationRequest, default_channel_policy)
from livery_core.api.chatwoot_api import (  # noqa: E402
    handle_post as chatwoot_handle_post, inbound as chatwoot_inbound,
    conversation_stats, _require_conf as _cw_require_conf, _record_comms)

CW_CONF = {
    "chatwoot_api_token": "cw_tok_123",
    "chatwoot_webhook_secret": "cw_secret",
}


def _cw_fr():
    return fake_frappe.make_frappe(conf=CW_CONF)


def _make_cw_client(transport=None, inbox_ids=None):
    return ChatwootClient(
        base_url="http://chatwoot:3000",
        account_id="1",
        api_access_token="tok",
        inbox_ids=inbox_ids if inbox_ids is not None else {"whatsapp": "10", "email": "11", "sms": "12"},
        transport=transport,
    )


# --- ChatwootClient NotConfigured -------------------------------------------

def test_chatwoot_unconfigured_refuses_loudly():
    c = ChatwootClient(base_url=None, account_id=None, api_access_token=None)
    with pytest.raises(ChatwootNotConfigured):
        c.send_message("42", "hi")
    with pytest.raises(ChatwootNotConfigured):
        c.upsert_contact("+234801", "Ada", "lagos_vip")
    with pytest.raises(ChatwootNotConfigured):
        c.create_conversation("1", "10", "lagos_vip")


# --- Contact upsert idempotent ----------------------------------------------

def test_contact_upsert_creates_then_updates():
    store = {"contacts": []}

    def fake_transport(method, url, headers, body):
        if method == "GET" and "/contacts/search" in url:
            return {"payload": store["contacts"]}
        if method == "POST" and "/contacts" in url:
            cid = len(store["contacts"]) + 1
            store["contacts"].append({
                "id": cid,
                "name": body.get("name"),
                "custom_attributes": body.get("custom_attributes", {}),
            })
            return {"payload": {"contact": {"id": cid}}}
        if method == "PUT" and "/contacts/" in url:
            cid = int(url.split("/contacts/")[-1])
            for c in store["contacts"]:
                if c["id"] == cid:
                    c["name"] = body.get("name", c["name"])
                    c["custom_attributes"] = body.get("custom_attributes", c["custom_attributes"])
            return {"payload": {"contact": {"id": cid}}}
        return {}

    c = _make_cw_client(transport=fake_transport)
    r1 = c.upsert_contact("+234801", "Ada", "lagos_vip", phone_number="+234801")
    assert r1.created and r1.contact_id == "1"

    r2 = c.upsert_contact("+234801", "Ada Updated", "lagos_vip")
    assert not r2.created and r2.contact_id == "1"
    assert store["contacts"][0]["name"] == "Ada Updated"


# --- Cross-tenant refusal ---------------------------------------------------

def test_contact_upsert_refuses_cross_tenant():
    def fake_transport(method, url, headers, body):
        if method == "GET" and "/contacts/search" in url:
            return {"payload": [{
                "id": 99,
                "custom_attributes": {"tenant": "other_tenant"},
            }]}
        return {}

    c = _make_cw_client(transport=fake_transport)
    with pytest.raises(ChatwootWebhookError, match="cross-tenant"):
        c.upsert_contact("+234801", "Ada", "lagos_vip")


# --- Conversation CRUD ------------------------------------------------------

def test_conversation_create_and_get():
    store = {"convs": {}}

    def fake_transport(method, url, headers, body):
        if method == "POST" and "/assignments" in url:
            cid = int(url.split("/conversations/")[-1].split("/assignments")[0])
            store["convs"][cid]["assignee_id"] = body.get("assignee_id")
            return {"payload": store["convs"][cid]}
        if method == "POST" and "/toggle_status" in url:
            cid = int(url.split("/conversations/")[-1].split("/toggle_status")[0])
            store["convs"][cid]["status"] = body.get("status", "open")
            return {"payload": store["convs"][cid]}
        if method == "POST" and "/conversations" in url:
            cid = len(store["convs"]) + 1
            store["convs"][cid] = {
                "id": cid, "status": body.get("status", "open"),
                "assignee_id": None,
            }
            return {"payload": store["convs"][cid]}
        if method == "GET" and "/conversations/" in url:
            cid = int(url.split("/conversations/")[-1])
            return {"payload": store["convs"].get(cid, {})}
        return {}

    c = _make_cw_client(transport=fake_transport)
    r = c.create_conversation("1", "10", "lagos_vip", status="open")
    assert r.conversation_id == "1" and r.status == "open"

    g = c.get_conversation("1")
    assert g.status == "open"

    u = c.update_conversation_status("1", "resolved")
    assert u.status == "resolved"

    a = c.assign_conversation("1", 42)
    assert a.assignee_id == 42


# --- Send message -----------------------------------------------------------

def test_send_message_returns_message_id():
    def fake_transport(method, url, headers, body):
        if method == "POST" and "/messages" in url:
            return {"payload": {"id": 101, "content": body.get("content")}}
        return {}

    c = _make_cw_client(transport=fake_transport)
    r = c.send_message("1", "Your driver is on the way.")
    assert r.message_id == "101" and r.status == "accepted"


# --- Channel → inbox routing ------------------------------------------------

def test_route_via_chatwoot_ng_whatsapp_first():
    c = _make_cw_client()
    req = NotificationRequest(
        tenant="lagos_vip", channel=Channel.WHATSAPP, to="+234801",
        template="tmpl_trip_assigned", body="hi",
        related_event_id="e1", related_booking="SO-1")
    inbox = route_via_chatwoot(req, c)
    assert inbox == "10"


def test_route_via_chatwoot_pt_email_first():
    c = _make_cw_client()
    req = NotificationRequest(
        tenant="lisboa_prime", channel=Channel.EMAIL, to="pax@x.com",
        template="tmpl_invoice_paid", body="Payment received",
        related_event_id="e2", related_booking="SO-2")
    inbox = route_via_chatwoot(req, c)
    assert inbox == "11"


def test_route_via_chatwoot_missing_inbox_raises():
    c = _make_cw_client(inbox_ids={})
    req = NotificationRequest(
        tenant="lagos_vip", channel=Channel.WHATSAPP, to="+234801",
        template="tmpl_trip_assigned", body="hi",
        related_event_id="e1", related_booking="SO-1")
    with pytest.raises(ChatwootNotConfigured, match="no inbox"):
        route_via_chatwoot(req, c)


# --- Email channel in policy ------------------------------------------------

def test_default_channel_policy_includes_email_for_invoices():
    order = default_channel_policy("PT", "invoice.paid")
    assert order[0] == Channel.EMAIL
    assert Channel.SMS in order


def test_default_channel_policy_ng_still_whatsapp_first():
    order = default_channel_policy("NG", "booking.created")
    assert order[0] == Channel.WHATSAPP
    assert Channel.SMS in order


def test_default_channel_policy_pt_non_invoice_no_email_first():
    order = default_channel_policy("PT", "booking.created")
    assert order[0] == Channel.SMS
    assert Channel.EMAIL not in order


# --- Identity mapping helpers -----------------------------------------------

def test_contact_attrs_from_entity():
    attrs = contact_attrs_from_entity(
        "passenger", "pax-1", "Ada Okafor",
        phone="+234801", email="ada@x.com", tenant="lagos_vip")
    assert attrs["name"] == "Ada Okafor"
    assert attrs["phone_number"] == "+234801"
    assert attrs["email"] == "ada@x.com"
    assert attrs["tenant"] == "lagos_vip"
    assert attrs["entity_type"] == "passenger"


# --- Webhook normalisation — message_created --------------------------------

def _cw_message_payload(content="hello", msg_type=0, sender=None):
    return {
        "event": "message_created",
        "data": {
            "conversation": {
                "id": 42,
                "inbox_id": 10,
                "contact": {"id": 7, "name": "Ada", "phone_number": "+234801",
                            "custom_attributes": {"tenant": "lagos_vip"}},
            },
            "message": {
                "id": 99,
                "content": content,
                "message_type": msg_type,
                "sender": sender or {"name": "Ada", "phone_number": "+234801"},
            },
        },
    }


def test_normalize_inbound_message_created_incoming():
    payload = _cw_message_payload("please add water", msg_type=0)
    ev = normalize_inbound(payload, tenant="lagos_vip")
    assert ev.event_type == "message_created"
    assert ev.direction == "incoming"
    assert ev.content == "please add water"
    assert ev.conversation_id == "42"
    assert ev.contact_id == "7"
    assert ev.sender_name == "Ada"
    assert ev.sender_phone == "+234801"
    assert ev.verified is False  # no shared_secret


def test_normalize_inbound_message_created_outgoing():
    payload = _cw_message_payload("Your driver is on the way.", msg_type=1)
    ev = normalize_inbound(payload)
    assert ev.direction == "outgoing"


def test_normalize_inbound_extracts_booking_ref():
    payload = _cw_message_payload("Ref SO-1234 confirmed", msg_type=0)
    ev = normalize_inbound(payload)
    assert ev.booking_ref == "SO-1234"


def test_normalize_inbound_conversation_created():
    payload = {
        "event": "conversation_created",
        "data": {
            "conversation": {
                "id": 55,
                "inbox_id": 11,
                "contact": {"id": 8, "name": "Corp", "email": "corp@x.com",
                            "custom_attributes": {"tenant": "lisboa_prime"}},
            },
        },
    }
    ev = normalize_inbound(payload)
    assert ev.event_type == "conversation_created"
    assert ev.conversation_id == "55"
    assert ev.sender_email == "corp@x.com"


def test_normalize_inbound_status_changed():
    payload = {
        "event": "conversation_status_changed",
        "data": {
            "conversation": {
                "id": 42,
                "inbox_id": 10,
                "contact": {"id": 7},
            },
            "status": "resolved",
        },
    }
    ev = normalize_inbound(payload)
    assert ev.event_type == "conversation_status_changed"
    assert ev.content == "resolved"
    assert ev.direction == "system"


def test_normalize_inbound_unknown_event_raises():
    with pytest.raises(ChatwootWebhookError, match="unhandled"):
        normalize_inbound({"event": "contact_deleted", "data": {}})


def test_normalize_inbound_bad_payload_raises():
    with pytest.raises(ChatwootWebhookError, match="not an object"):
        normalize_inbound("not-json")
    with pytest.raises(ChatwootWebhookError, match="missing data"):
        normalize_inbound({"event": "message_created"})


# --- Webhook verification honesty -------------------------------------------

def test_verify_webhook_token_when_no_secret_returns_false():
    assert verify_webhook_token(b"body", None, None, None) is False
    assert verify_webhook_token(b"body", "tok", None, None) is False


def test_verify_webhook_token_with_secret_matches():
    secret = "shh"
    body = b'{"event":"test"}'
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert verify_webhook_token(body, expected, None, secret) is True
    assert verify_webhook_token(body, "wrong", None, secret) is False


def test_normalize_inbound_verified_true_when_token_matches():
    secret = "shh"
    body = json.dumps(_cw_message_payload()).encode()
    token = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    ev = normalize_inbound(
        json.loads(body), shared_secret=secret,
        token_header=token, raw_body=body)
    assert ev.verified is True


def test_normalize_inbound_verified_false_when_no_secret():
    payload = _cw_message_payload()
    ev = normalize_inbound(payload, raw_body=b"body")
    assert ev.verified is False


# --- Chatwoot API endpoint — handle_post flows ------------------------------

def test_chatwoot_handle_post_incoming_message_creates_comms_and_event():
    fr = _cw_fr()
    payload = _cw_message_payload("please add water", msg_type=0)
    result = chatwoot_handle_post(fr, payload)
    assert result["processed"] is True
    assert result["event_type"] == "message_created"
    assert result["verified"] is False

    outbox = fr.get_all("Livery Event Outbox", filters={})
    evs = [o for o in outbox if o.type == "concierge.inbound_chatwoot"]
    assert len(evs) == 1
    p = json.loads(evs[0].payload)
    assert p["text"] == "please add water"
    assert p["from_phone"] == "+234801"


def test_chatwoot_handle_post_links_booking_ref_to_ride():
    fr = _cw_fr()
    fr.get_doc({
        "doctype": "Livery Ride",
        "name": "RIDE-CW-1",
        "status": "QUOTED",
        "sales_order": "SO-CW-99",
        "service_class": "sedan",
        "pickup_at": "2026-12-10 10:00:00",
        "pickup_address": "R. A 1", "dropoff_address": "Airport",
        "pickup_lat": 0.0, "pickup_lng": 0.0,
        "dropoff_lat": 0.0, "dropoff_lng": 0.0,
        "quoted_minor": 5000, "final_minor": 5200, "currency": "EUR",
        "passenger_contact": "pax@x.com",
    }).insert()

    payload = _cw_message_payload("Ref SO-CW-99 confirmed", msg_type=0)
    result = chatwoot_handle_post(fr, payload)
    assert result["booking_ref"] == "SO-CW-99"

    outbox = fr.get_all("Livery Event Outbox", filters={})
    evs = [o for o in outbox if o.type == "concierge.inbound_chatwoot"]
    assert len(evs) == 1
    p = json.loads(evs[0].payload)
    assert p["ride_id"] == "RIDE-CW-1"


def test_chatwoot_handle_post_conversation_created():
    fr = _cw_fr()
    payload = {
        "event": "conversation_created",
        "data": {
            "conversation": {
                "id": 55,
                "inbox_id": 11,
                "contact": {"id": 8, "name": "Corp", "email": "corp@x.com"},
            },
        },
    }
    result = chatwoot_handle_post(fr, payload)
    assert result["processed"] is True
    assert result["event_type"] == "conversation_created"


def test_chatwoot_handle_post_status_changed():
    fr = _cw_fr()
    payload = {
        "event": "conversation_status_changed",
        "data": {
            "conversation": {
                "id": 42,
                "inbox_id": 10,
                "contact": {"id": 7},
            },
            "status": "resolved",
        },
    }
    result = chatwoot_handle_post(fr, payload)
    assert result["processed"] is True
    assert result["event_type"] == "conversation_status_changed"


# --- Chatwoot API — unconfigured --------------------------------------------

def test_chatwoot_unconfigured_honest_error():
    fr = fake_frappe.make_frappe(conf={})
    with pytest.raises(ChatwootNotConfigured):
        _cw_require_conf(fr)


# --- Chatwoot API — conversation stats --------------------------------------

def test_conversation_stats_honest_when_unwired():
    fr = _cw_fr()
    # Simulate a bench where the DocType does not exist yet
    def _raise(*a, **k):
        raise RuntimeError("DocType Livery Communication not found")
    fr.get_all = _raise
    out = conversation_stats(fr=fr)
    assert out["wired"] is False
    assert out["conversations"] == 0


def test_conversation_stats_counts_when_wired():
    fr = _cw_fr()
    # Manually insert comms records
    fr.get_doc({
        "doctype": "Livery Communication",
        "name": "comm-1",
        "comms_key": "comm-1",
        "tenant": "lagos_vip",
        "conversation_id": "c1",
        "channel": "whatsapp",
        "direction": "incoming",
        "content": "hi",
    }).insert()
    fr.get_doc({
        "doctype": "Livery Communication",
        "name": "comm-2",
        "comms_key": "comm-2",
        "tenant": "lisboa_prime",
        "conversation_id": "c2",
        "channel": "email",
        "direction": "incoming",
        "content": "invoice",
    }).insert()
    out = conversation_stats(fr=fr)
    assert out["wired"] is True
    assert out["messages"] == 2
    assert out["conversations"] == 2
    assert out["by_tenant"]["lagos_vip"] == 1
    assert out["by_channel"]["email"] == 1


# --- Chatwoot API — bench wrapper request context ---------------------------

def test_chatwoot_inbound_post_via_mock_request():
    fr = _cw_fr()
    body = json.dumps(_cw_message_payload()).encode()
    fr.request = type("request", (), {
        "method": "POST",
        "args": {},
        "get_data": lambda *a, **k: body,
        "headers": {},
    })()
    result = chatwoot_inbound(fr=fr)
    assert result["processed"] is True
    assert result["event_type"] == "message_created"


def test_chatwoot_inbound_without_request_context_raises():
    fr = _cw_fr()
    with pytest.raises(ValueError, match="request context"):
        chatwoot_inbound(fr=fr)
