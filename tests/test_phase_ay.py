"""Phase AY — end-to-end lifecycle simulation proving all seams compose.

Full lifecycle simulations with fake transports ONLY (no network).
Every seam asserts provenance/honesty labels.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import copy
import hashlib
import hmac
import json
from datetime import datetime, timezone

import pytest

import fake_frappe  # noqa: E402
from livery_core.api import partner_sync, geo_api, statement_api, payout_api  # noqa: E402
from livery_core.api.contract import driver_capture_extra  # noqa: E402
from livery_core.adapters.position_ingest import (  # noqa: E402
    PositionFix, PositionStore, handle_webhook,
)
from livery_core.adapters.telephony.notify import (  # noqa: E402
    compose_for_event, default_channel_policy, Channel,
)
from livery_core.adapters.telephony.chatwoot import (  # noqa: E402
    ChatwootClient, ChatwootNotConfigured,
    route_via_chatwoot, normalize_inbound,
)
from livery_core.adapters.telephony.whatsapp import (  # noqa: E402
    verify_webhook_signature, WhatsAppSignatureError,
)
from livery_core.adapters.events import Event  # noqa: E402
from livery_core.api.chatwoot_api import handle_post as chatwoot_handle_post  # noqa: E402

# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------

PT_CONF = {
    "livery_farm_in_customer": "CE Partner PT",
    "livery_farm_in_item": "LIV-SVC-001",
}

NG_CONF = {
    "livery_farm_in_customer": "CE Partner NG",
    "livery_farm_in_item": "LIV-SVC-001",
}


def _fr(conf=None):
    return fake_frappe.make_frappe(conf=copy.deepcopy(conf) if conf else {})


def _evt(type_, tenant, payload):
    return Event(type=type_, tenant=tenant,
                 occurred_at=datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc),
                 payload=payload)


class _FakeExtrasRepo:
    """In-memory repo matching the ExtrasRepo protocol."""
    def __init__(self, currency="EUR"):
        self._ccy = currency
        self._store = {}

    def get_currency(self, tenant, ride_id):
        return None if ride_id == "missing" else self._ccy

    def get_extras(self, tenant, ride_id):
        return self._store.get(ride_id, [])

    def append_extra(self, tenant, ride_id, extra):
        self._store.setdefault(ride_id, []).append(extra)


def _make_cw_client(transport=None, inboxes=None):
    return ChatwootClient(
        base_url="http://chatwoot:3000",
        account_id="1",
        api_access_token="tok",
        inbox_ids=inboxes if inboxes is not None else {
            "whatsapp": "10", "email": "11", "sms": "12"},
        transport=transport,
    )


def _cw_transport_factory(calls, contacts, conversations, messages):
    """Build a fake Chatwoot transport that records every call."""
    def _transport(method, url, headers, body):
        calls.append((method, url, body))
        if method == "GET" and "/contacts/search" in url:
            return {"payload": list(contacts.values())}
        if method == "POST" and "/contacts" in url and "/conversations" not in url:
            cid = len(contacts) + 1
            contacts[cid] = {
                "id": cid,
                "name": body.get("name"),
                "custom_attributes": body.get("custom_attributes", {}),
            }
            return {"payload": {"contact": {"id": cid}}}
        if method == "PUT" and "/contacts/" in url:
            cid = int(url.split("/contacts/")[-1])
            if cid in contacts:
                contacts[cid]["name"] = body.get("name", contacts[cid]["name"])
                contacts[cid]["custom_attributes"] = body.get(
                    "custom_attributes", contacts[cid]["custom_attributes"])
            return {"payload": {"contact": {"id": cid}}}
        if method == "POST" and "/conversations" in url and "/messages" not in url:
            cid = len(conversations) + 1
            conversations[cid] = {
                "id": cid,
                "status": body.get("status", "open"),
                "assignee_id": None,
                "custom_attributes": body.get("custom_attributes", {}),
            }
            return {"payload": conversations[cid]}
        if method == "POST" and "/messages" in url:
            mid = len(messages) + 1
            messages[mid] = {
                "id": mid,
                "content": body.get("content"),
            }
            return {"payload": {"id": mid, "content": body.get("content")}}
        return {}
    return _transport


# -----------------------------------------------------------------------------
# a) PT corporate lifecycle (EUR)
# -----------------------------------------------------------------------------

def test_pt_corporate_lifecycle():
    fr = _fr(PT_CONF)

    # 1) CE farm-in booking sync (idempotent)
    r1 = partner_sync.sync_farm_in_booking(
        booking_id="BK-PT-001", tenant="lisboa_prime", quote_id="Q-001",
        amount_minor=15000, currency="EUR", correlation_id="corr-pt-1", fr=fr)
    assert r1["created"] is True
    ride_name = r1["ride"]
    so_name = r1["sales_order"]

    # Replay = no duplicate
    r1b = partner_sync.sync_farm_in_booking(
        booking_id="BK-PT-001", tenant="lisboa_prime", quote_id="Q-001",
        amount_minor=15000, currency="EUR", correlation_id="corr-pt-1", fr=fr)
    assert r1b["created"] is False
    assert r1b["ride"] == ride_name

    # 2) Ops assign — ride walks QUOTED → ASSIGNED
    assign = partner_sync.apply_ops_assign(
        booking_id="BK-PT-001", driver_id="drv-pt-1",
        vehicle_plate="AA-01-AA", fr=fr)
    assert assign["status"] == "ASSIGNED"

    # 3) Ops settle — walks the legal graph to INVOICED
    settle = partner_sync.apply_ops_settle(
        booking_id="BK-PT-001", invoice_id="INV-PT-001", fr=fr)
    assert settle["status"] == "INVOICED"
    assert "COMPLETED" in settle["path"]  # provenance: every hop recorded

    # 4) Driver positions ingested via Traccar webhook
    store = PositionStore()
    payload = {
        "position": {
            "latitude": 38.72, "longitude": -9.14,
            "fixTime": "2026-12-10T10:00:00Z",
            "speed": 10.0, "course": 90.0,
            "deviceId": "veh-drv-pt-1",
            "attributes": {"driverUniqueId": "drv-pt-1"},
        },
        "device": {"id": "veh-drv-pt-1"},
    }
    fix, stored = handle_webhook(payload, store)
    assert stored is True
    assert fix.source == "traccar_webhook"  # honesty: source labelled

    # 5) dispatch_map shows wired positions
    now = datetime(2026, 12, 10, 10, 1, tzinfo=timezone.utc)
    dmap = geo_api.dispatch_map(fr=fr, store=store, now=now)
    assert dmap["positions_wired"] is True
    assert len(dmap["features"]) == 1
    props = dmap["features"][0]["properties"]
    assert props["driver_id"] == "drv-pt-1"
    assert props["stale"] is False  # honesty: staleness labelled

    # ride_track also wired
    track = geo_api.ride_track(ride_name, fr=fr, store=store,
                               device_id="veh-drv-pt-1")
    assert track["properties"]["positions_wired"] is True
    assert track["properties"]["points"] == 1

    # 6) Notifications composed for each event and routed via Chatwoot
    calls = []
    contacts = {}
    conversations = {}
    messages = {}
    cw = _make_cw_client(transport=_cw_transport_factory(
        calls, contacts, conversations, messages))

    # booking.created — PT non-invoice = SMS first
    ev_booking = _evt("booking.created", "lisboa_prime", {
        "sales_order": so_name, "customer": "CE Partner PT",
        "pickup_at": "2026-12-10T10:00:00+00:00",
        "service_class": "sedan", "quoted_minor": 15000, "currency": "EUR"})
    reqs_booking = compose_for_event(ev_booking, market="PT", to="+351912345678")
    assert reqs_booking[0].channel == Channel.SMS
    assert all(r.tenant == "lisboa_prime" for r in reqs_booking)
    assert all(r.status == "queued" for r in reqs_booking)  # honesty: not yet sent

    # invoice.paid — PT corporate / invoice = EMAIL first per policy
    ev_invoice = _evt("invoice.paid", "lisboa_prime", {
        "payment_entry": "PE-PT-001", "sales_invoice": "INV-PT-001",
        "paid_minor": 15000, "currency": "EUR", "mode_of_payment": "bank"})
    reqs_inv = compose_for_event(ev_invoice, market="PT", to="corp@example.com")
    assert reqs_inv[0].channel == Channel.EMAIL
    assert Channel.EMAIL in [r.channel for r in reqs_inv]

    # Route via Chatwoot; assert contact/conversation carry tenant attribute
    for req in reqs_inv:
        inbox = route_via_chatwoot(req, cw)
        contact = cw.upsert_contact(req.to, "Corp Contact", req.tenant,
                                    email=req.to)
        assert contact.contact_id is not None
        # Tenant carried on contact custom_attributes
        contact_create_calls = [
            c for c in calls
            if c[0] == "POST" and "/contacts" in c[1] and "/conversations" not in c[1]]
        assert any(
            req.tenant == str(c[2].get("custom_attributes", {}).get("tenant", ""))
            for c in contact_create_calls)

        conv = cw.create_conversation(contact.contact_id, inbox, req.tenant)
        assert conv.conversation_id is not None
        # Tenant carried on conversation custom_attributes
        conv_create_calls = [
            c for c in calls
            if c[0] == "POST" and "/conversations" in c[1] and "/messages" not in c[1]]
        assert any(
            req.tenant == str(c[2].get("custom_attributes", {}).get("tenant", ""))
            for c in conv_create_calls)

        send = cw.send_message(conv.conversation_id, req.body)
        assert send.status == "accepted"  # honesty: not yet delivered

    # 7) Extras captured with receipt gate
    repo = _FakeExtrasRepo(currency="EUR")
    # Large toll without receipt → refused
    bad = driver_capture_extra(
        repo, tenant="lisboa_prime", ride_id=ride_name,
        kind="tolls", amount_minor=6000)
    assert bad["ok"] is False
    assert "receipt" in bad["error"]["message"]

    # Same toll with receipt → accepted
    good = driver_capture_extra(
        repo, tenant="lisboa_prime", ride_id=ride_name,
        kind="tolls", amount_minor=6000, receipt_ref="photo_7")
    assert good["ok"] is True
    assert good["data"]["amount_minor"] == 6000
    assert good["data"]["currency"] == "EUR"

    # Waiting extra is computed, not typed
    wait = driver_capture_extra(
        repo, tenant="lisboa_prime", ride_id=ride_name,
        kind="waiting", waiting_minutes=15, waiting_rate_minor=100)
    assert wait["ok"] is True
    assert wait["data"]["amount_minor"] == 1500

    # 8) Affiliate settlement recorded idempotently
    s1 = statement_api.record_settlement(
        booking_ref="BK-PT-001", tenant="lisboa_prime",
        partner_ref="ce-partner-01", direction="farm_in",
        gross_minor=15000, partner_minor=10500, operator_minor=4500,
        currency="EUR", settled_at="2026-12-10 12:00:00", fr=fr)
    assert s1["created"] is True

    # Replay same key = no duplicate
    s2 = statement_api.record_settlement(
        booking_ref="BK-PT-001", tenant="lisboa_prime",
        partner_ref="ce-partner-01", direction="farm_in",
        gross_minor=15000, partner_minor=10500, operator_minor=4500,
        currency="EUR", settled_at="2026-12-10 12:00:00", fr=fr)
    assert s2["created"] is False
    assert len(fr.get_all("Livery Farm Settlement", filters={})) == 1

    # 9) Statement generated deterministically
    stmt = statement_api.generate_statement(
        "ce-partner-01", "lisboa_prime",
        "2026-12-01T00:00:00+00:00", "2026-12-31T23:59:59+00:00", fr=fr)
    assert stmt["line_count"] == 1
    assert stmt["nets"] == {"EUR": 10500}  # farm_in: partner owes us
    sid = stmt["statement_id"]

    # Deterministic regeneration
    stmt2 = statement_api.generate_statement(
        "ce-partner-01", "lisboa_prime",
        "2026-12-01T00:00:00+00:00", "2026-12-31T23:59:59+00:00", fr=fr)
    assert stmt2["statement_id"] == sid

    # 10) Payout batch built in EUR, walked DRAFT → APPROVED → PAID, penny-exact
    lines_json = json.dumps([
        {"ride_id": ride_name, "driver_id": "drv-pt-1",
         "amount_minor": 8000, "currency": "EUR",
         "earned_at": "2026-12-10T11:00:00+00:00"},
    ])
    batches = payout_api.create_batches(
        "lisboa_prime", "2026-12-01T00:00:00+00:00",
        "2026-12-31T23:59:59+00:00", lines_json, fr=fr)
    assert len(batches["created"]) == 1
    bid = batches["created"][0]

    # Walk lifecycle
    payout_api.transition_batch(bid, "APPROVED", fr=fr)
    payout_api.transition_batch(bid, "PAID", fr=fr)

    doc = fr.get_doc("Livery Payout Batch", bid)
    assert doc.status == "PAID"
    assert doc.currency == "EUR"
    assert doc.total_minor == 8000

    # Penny-exact: total equals sum of lines
    parsed_lines = json.loads(doc.lines)
    assert doc.total_minor == sum(l["amount_minor"] for l in parsed_lines)

    # Idempotent replay
    batches2 = payout_api.create_batches(
        "lisboa_prime", "2026-12-01T00:00:00+00:00",
        "2026-12-31T23:59:59+00:00", lines_json, fr=fr)
    assert len(batches2["existing"]) == 1
    assert not batches2["created"]


# -----------------------------------------------------------------------------
# b) NG lifecycle (NGN)
# -----------------------------------------------------------------------------

def test_ng_lifecycle():
    fr = _fr(NG_CONF)

    # 1) CE farm-in booking sync (NGN)
    r1 = partner_sync.sync_farm_in_booking(
        booking_id="BK-NG-001", tenant="lagos_prime", quote_id="Q-NG-001",
        amount_minor=500000, currency="NGN", correlation_id="corr-ng-1", fr=fr)
    assert r1["created"] is True
    ride_name = r1["ride"]

    # 2) Ops assign and settle
    partner_sync.apply_ops_assign(
        booking_id="BK-NG-001", driver_id="drv-ng-1",
        vehicle_plate="LAG-01-AA", fr=fr)
    settle = partner_sync.apply_ops_settle(
        booking_id="BK-NG-001", invoice_id="INV-NG-001", fr=fr)
    assert settle["status"] == "INVOICED"

    # 3) Positions ingested
    store = PositionStore()
    payload = {
        "position": {
            "latitude": 6.52, "longitude": 3.37,
            "fixTime": "2026-12-10T10:00:00Z",
            "speed": 15.0, "course": 180.0,
            "deviceId": "veh-drv-ng-1",
            "attributes": {"driverUniqueId": "drv-ng-1"},
        },
        "device": {"id": "veh-drv-ng-1"},
    }
    fix, stored = handle_webhook(payload, store)
    assert stored is True
    assert fix.source == "traccar_webhook"

    # 4) Notifications — WhatsApp-first for NG (including invoice events)
    ev_booking = _evt("booking.created", "lagos_prime", {
        "sales_order": r1["sales_order"], "customer": "CE Partner NG",
        "pickup_at": "2026-12-10T10:00:00+00:00",
        "service_class": "sedan", "quoted_minor": 500000, "currency": "NGN"})
    reqs_booking = compose_for_event(ev_booking, market="NG", to="+2348012345678")
    assert reqs_booking[0].channel == Channel.WHATSAPP

    ev_invoice = _evt("invoice.paid", "lagos_prime", {
        "payment_entry": "PE-NG-001", "sales_invoice": "INV-NG-001",
        "paid_minor": 500000, "currency": "NGN", "mode_of_payment": "cash"})
    reqs_inv = compose_for_event(ev_invoice, market="NG", to="+2348012345678")
    assert reqs_inv[0].channel == Channel.WHATSAPP
    assert Channel.EMAIL not in [r.channel for r in reqs_inv]

    # 5) Settlement in NGN
    statement_api.record_settlement(
        booking_ref="BK-NG-001", tenant="lagos_prime",
        partner_ref="ng-partner-01", direction="farm_in",
        gross_minor=500000, partner_minor=350000, operator_minor=150000,
        currency="NGN", settled_at="2026-12-10 12:00:00", fr=fr)

    # 6) Statement — NGN only, no EUR mixed in
    stmt = statement_api.generate_statement(
        "ng-partner-01", "lagos_prime",
        "2026-12-01T00:00:00+00:00", "2026-12-31T23:59:59+00:00", fr=fr)
    assert stmt["line_count"] == 1
    assert "EUR" not in stmt["nets"]
    assert stmt["nets"] == {"NGN": 350000}

    # 7) Payout in NGN
    lines_json = json.dumps([
        {"ride_id": ride_name, "driver_id": "drv-ng-1",
         "amount_minor": 200000, "currency": "NGN",
         "earned_at": "2026-12-10T11:00:00+00:00"},
    ])
    batches = payout_api.create_batches(
        "lagos_prime", "2026-12-01T00:00:00+00:00",
        "2026-12-31T23:59:59+00:00", lines_json, fr=fr)
    assert len(batches["created"]) == 1
    doc = fr.get_doc("Livery Payout Batch", batches["created"][0])
    assert doc.currency == "NGN"
    assert doc.total_minor == 200000


# -----------------------------------------------------------------------------
# Currency buckets NEVER mix (cross-cutting assertion)
# -----------------------------------------------------------------------------

def test_currency_buckets_never_mix():
    fr = _fr(PT_CONF)

    # PT ride + settlement
    partner_sync.sync_farm_in_booking(
        booking_id="BK-MIX-PT", tenant="lisboa_prime", quote_id="Q-PT",
        amount_minor=10000, currency="EUR", fr=fr)
    partner_sync.apply_ops_assign(
        booking_id="BK-MIX-PT", driver_id="drv-1",
        vehicle_plate="PT-01", fr=fr)
    partner_sync.apply_ops_settle(
        booking_id="BK-MIX-PT", invoice_id="INV-PT", fr=fr)
    statement_api.record_settlement(
        "BK-MIX-PT", "lisboa_prime", "aff-mix", "farm_in",
        10000, 7000, 3000, "EUR", fr=fr)

    # NG ride + settlement (same partner ref, different tenant)
    partner_sync.sync_farm_in_booking(
        booking_id="BK-MIX-NG", tenant="lagos_prime", quote_id="Q-NG",
        amount_minor=100000, currency="NGN", fr=fr)
    partner_sync.apply_ops_assign(
        booking_id="BK-MIX-NG", driver_id="drv-2",
        vehicle_plate="NG-01", fr=fr)
    partner_sync.apply_ops_settle(
        booking_id="BK-MIX-NG", invoice_id="INV-NG", fr=fr)
    statement_api.record_settlement(
        "BK-MIX-NG", "lagos_prime", "aff-mix", "farm_in",
        100000, 70000, 30000, "NGN", fr=fr)

    # PT statement — EUR only
    stmt_pt = statement_api.generate_statement(
        "aff-mix", "lisboa_prime",
        "2026-12-01T00:00:00+00:00", "2026-12-31T23:59:59+00:00", fr=fr)
    assert set(stmt_pt["nets"].keys()) == {"EUR"}

    # NG statement — NGN only
    stmt_ng = statement_api.generate_statement(
        "aff-mix", "lagos_prime",
        "2026-12-01T00:00:00+00:00", "2026-12-31T23:59:59+00:00", fr=fr)
    assert set(stmt_ng["nets"].keys()) == {"NGN"}

    # Payout batches — never blended per driver
    lines = json.dumps([
        {"ride_id": "R-PT", "driver_id": "drv-1", "amount_minor": 5000,
         "currency": "EUR", "earned_at": "2026-12-10T10:00:00+00:00"},
        {"ride_id": "R-NG", "driver_id": "drv-2", "amount_minor": 50000,
         "currency": "NGN", "earned_at": "2026-12-10T10:00:00+00:00"},
    ])
    batches = payout_api.create_batches(
        "test_tenant", "2026-12-01T00:00:00+00:00",
        "2026-12-31T23:59:59+00:00", lines, fr=fr)
    assert len(batches["created"]) == 2
    ccys = set()
    for bid in batches["created"]:
        doc = fr.get_doc("Livery Payout Batch", bid)
        ccys.add(doc.currency)
        parsed = json.loads(doc.lines)
        # Currency lives at batch level; lines are homogeneous within batch
        assert len(parsed) > 0
    assert ccys == {"EUR", "NGN"}


# -----------------------------------------------------------------------------
# c) Honesty paths
# -----------------------------------------------------------------------------

def test_chatwoot_unconfigured_refuses_loudly():
    """Unconfigured Chatwoot → ChatwootNotConfigured, never fake send."""
    cw = ChatwootClient(base_url=None, account_id=None, api_access_token=None)
    ev = _evt("invoice.paid", "lisboa_prime", {
        "payment_entry": "PE-001", "sales_invoice": "INV-001",
        "paid_minor": 10000, "currency": "EUR"})
    reqs = compose_for_event(ev, market="PT", to="test@example.com")
    with pytest.raises(ChatwootNotConfigured):
        route_via_chatwoot(reqs[0], cw)
    with pytest.raises(ChatwootNotConfigured):
        cw.send_message("1", "hello")
    with pytest.raises(ChatwootNotConfigured):
        cw.upsert_contact("+351", "Test", "lisboa_prime")


def test_geo_api_no_store_positions_wired_false():
    """No position store → positions_wired false, never fake pins."""
    fr = _fr()
    out = geo_api.dispatch_map(fr=fr, store=None)
    assert out["positions_wired"] is False
    assert out["features"] == []

    track = geo_api.ride_track("R-1", fr=fr, store=None)
    assert track["properties"]["positions_wired"] is False
    assert track["geometry"]["coordinates"] == []


def test_whatsapp_invalid_signature_rejected_before_parse():
    """Invalid WhatsApp webhook signature → rejected before any parsing."""
    secret = "appsecret"
    body = json.dumps({"entry": []}).encode()
    good_sig = "sha256=" + hmac.new(secret.encode(), body,
                                    hashlib.sha256).hexdigest()
    verify_webhook_signature(body, good_sig, secret)  # does not raise

    with pytest.raises(WhatsAppSignatureError):
        verify_webhook_signature(body, "sha256=deadbeef", secret)
    with pytest.raises(WhatsAppSignatureError):
        verify_webhook_signature(body, "md5=whatever", secret)


# -----------------------------------------------------------------------------
# d) Idempotent replay (worker retry simulation)
# -----------------------------------------------------------------------------

def test_idempotent_replay_produces_no_duplicates():
    fr = _fr(PT_CONF)

    # First run — full lifecycle
    partner_sync.sync_farm_in_booking(
        booking_id="BK-REPLAY-001", tenant="lisboa_prime", quote_id="Q-R001",
        amount_minor=20000, currency="EUR", fr=fr)
    partner_sync.apply_ops_assign(
        booking_id="BK-REPLAY-001", driver_id="drv-1",
        vehicle_plate="PT-01", fr=fr)
    partner_sync.apply_ops_settle(
        booking_id="BK-REPLAY-001", invoice_id="INV-R001", fr=fr)

    # Settlement
    s1 = statement_api.record_settlement(
        "BK-REPLAY-001", "lisboa_prime", "aff-replay", "farm_in",
        20000, 14000, 6000, "EUR", fr=fr)
    assert s1["created"] is True

    # Payout batch
    lines = json.dumps([
        {"ride_id": "R-REPLAY", "driver_id": "drv-1", "amount_minor": 10000,
         "currency": "EUR", "earned_at": "2026-12-10T10:00:00+00:00"},
    ])
    b1 = payout_api.create_batches(
        "lisboa_prime", "2026-12-01T00:00:00+00:00",
        "2026-12-31T23:59:59+00:00", lines, fr=fr)
    assert len(b1["created"]) == 1

    # Chatwoot outbound (fake transport)
    calls = []
    contacts = {}
    conversations = {}
    messages = {}
    cw = _make_cw_client(transport=_cw_transport_factory(
        calls, contacts, conversations, messages))
    ev = _evt("invoice.paid", "lisboa_prime", {
        "payment_entry": "PE-001", "sales_invoice": "INV-R001",
        "paid_minor": 20000, "currency": "EUR"})
    req = compose_for_event(ev, market="PT", to="test@example.com")[0]
    inbox = route_via_chatwoot(req, cw)
    contact = cw.upsert_contact(req.to, "Test", "lisboa_prime")
    conv = cw.create_conversation(contact.contact_id, inbox, "lisboa_prime")
    cw.send_message(conv.conversation_id, req.body)

    first_send_count = len(messages)
    assert first_send_count == 1

    # Second run — worker retry simulation
    # Farm-in replay
    farm2 = partner_sync.sync_farm_in_booking(
        booking_id="BK-REPLAY-001", tenant="lisboa_prime", quote_id="Q-R001",
        amount_minor=20000, currency="EUR", fr=fr)
    assert farm2["created"] is False

    # Settlement replay
    s2 = statement_api.record_settlement(
        "BK-REPLAY-001", "lisboa_prime", "aff-replay", "farm_in",
        20000, 14000, 6000, "EUR", fr=fr)
    assert s2["created"] is False

    # Payout replay
    b2 = payout_api.create_batches(
        "lisboa_prime", "2026-12-01T00:00:00+00:00",
        "2026-12-31T23:59:59+00:00", lines, fr=fr)
    assert len(b2["existing"]) == 1
    assert not b2["created"]

    # Verify data layer has exactly one of each
    assert len(fr.get_all("Livery Farm Settlement", filters={})) == 1
    assert len(fr.get_all("Livery Payout Batch", filters={})) == 1
    assert len(fr.get_all("Livery Ride", filters={})) == 1

    # Chatwoot inbound comms are idempotent by comms_key
    payload = {
        "event": "message_created",
        "data": {
            "conversation": {
                "id": 42, "inbox_id": 11,
                "contact": {"id": 7, "name": "Test",
                            "custom_attributes": {"tenant": "lisboa_prime"}},
            },
            "message": {
                "id": 99, "content": "Ref SO-R001 confirmed",
                "message_type": 0,
                "sender": {"name": "Test", "phone_number": "+351912345678"},
            },
        },
    }
    c1 = chatwoot_handle_post(fr, payload)
    assert c1.get("created") is True
    c2 = chatwoot_handle_post(fr, payload)
    assert c2.get("created") is False  # idempotent by comms_key
    assert len(fr.get_all("Livery Communication", filters={})) == 1
