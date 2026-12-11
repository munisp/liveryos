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
