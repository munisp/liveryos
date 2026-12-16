"""Phase AM — bench integration proven without a bench.

The Phase-2..AL gap was honest: four files imported frappe and had never
executed. This suite runs their REAL code paths against fake_frappe (an
in-memory bench): outbox emit → dispatch → publish/dead-letter/requeue,
Livery Ride transition law, bi-directional partner sync (farm-in creates
ERPNext records; ops actions walk the ride; invoice.paid carries the
booking id back to CE), and fail-closed config.
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

import fake_frappe  # noqa: E402

from livery_core.adapters import events  # noqa: E402
from livery_core.adapters.frappe_outbox import (  # noqa: E402
    OUTBOX_DOCTYPE, OutboxNotWired, build_deliver, dispatch_pending,
    emit, requeue_dead, stats)
from livery_core.adapters.outbox import DeliveryError  # noqa: E402
from livery_core.api import partner_sync  # noqa: E402
from livery_core.api.partner_sync import SyncNotConfigured  # noqa: E402
from livery_core.dispatch.doctype.livery_ride.livery_ride import (  # noqa: E402
    IllegalTransition, assert_transition, transition_path)

NOW = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
CONF = {"livery_ce_webhook_url": "https://ce.example/webhooks/liveryos",
        "livery_webhook_secret": "whsec",
        "livery_farm_in_customer": "Concierge Engine (farm-in)",
        "livery_farm_in_item": "Chauffeur Service"}


def ev(event_id="evt_am_1", type_="booking.created", **payload):
    payload.setdefault("booking_id", "bk_am")   # CE only takes its bookings
    e = events.Event(type_, "lisboa_prime", NOW, payload)
    object.__setattr__(e, "event_id", event_id)
    return e


# --- transition law ---------------------------------------------------------

def test_transition_graph_enforced():
    assert_transition("QUOTED", "ASSIGNED")
    try:
        assert_transition("QUOTED", "INVOICED")
        assert False
    except IllegalTransition as e:
        assert "ASSIGNED" in str(e)
    assert transition_path("QUOTED", "INVOICED") == [
        "ASSIGNED", "EN_ROUTE", "AT_PICKUP", "IN_PROGRESS", "COMPLETED",
        "INVOICED"]
    assert transition_path("CANCELLED", "INVOICED") is None


def test_ride_doc_class_enforces_graph_on_bench():
    fr = fake_frappe.make_frappe(conf=CONF)
    ride = fr.get_doc({"doctype": "Livery Ride", "sales_order": "SO-1",
                       "status": "QUOTED", "service_class": "sedan",
                       "pickup_at": None, "currency": "EUR"})
    ride.insert()
    ride.status = "INVOICED"      # illegal jump
    try:
        ride.save()
        assert False, "illegal transition must throw"
    except IllegalTransition:
        pass
    ride.status = "ASSIGNED"      # legal
    ride.save()
    born_assigned = fr.get_doc({"doctype": "Livery Ride",
                                "sales_order": "SO-2", "status": "ASSIGNED",
                                "service_class": "sedan", "pickup_at": None,
                                "currency": "EUR"})
    try:
        born_assigned.insert()
        assert False
    except ValueError:
        pass


# --- bench outbox -----------------------------------------------------------

def test_emit_dispatch_publish_cycle():
    fr = fake_frappe.make_frappe(conf=CONF)
    emit(ev(), fr=fr)
    # duplicate append is refused by the unique name (event_id)
    try:
        emit(ev(), fr=fr)
        assert False, "duplicate event_id must raise"
    except fake_frappe.frappe.DuplicateEntryError:
        pass
    sent = []
    summary = dispatch_pending(fr=fr, now=NOW,
                               deliver=lambda row: sent.append(row.event_id))
    assert summary == {"delivered": 1, "failed_retryable": 0,
                       "dead_lettered": 0, "skipped": 0}
    assert sent == ["evt_am_1"]
    assert stats(fr=fr) == {"pending": 0, "published": 1, "dead": 0}


def test_events_concierge_does_not_take_are_skipped_not_sent():
    fr = fake_frappe.make_frappe(conf=CONF)
    emit(ev("evt_desk", booking_id=""), fr=fr)           # desk-made ride
    emit(ev("evt_issued", type_="invoice.issued"), fr=fr)  # not a CE topic
    sent = []
    summary = dispatch_pending(fr=fr, now=NOW,
                               deliver=lambda row: sent.append(row.event_id))
    assert sent == [] and summary["skipped"] == 2
    assert stats(fr=fr) == {"pending": 0, "published": 0, "dead": 0}
    for name in ("evt_desk", "evt_issued"):
        d = fr.get_doc("Livery Event Outbox", name)
        assert d.status == "Skipped" and d.last_error.startswith("not sent")


def test_backoff_dead_letter_and_requeue():
    fr = fake_frappe.make_frappe(conf=CONF)
    emit(ev("evt_dl"), fr=fr)

    def fail(_):
        raise DeliveryError("subscriber down")

    now = NOW
    for i in range(8):  # attempts 1..8 -> dead at 8
        dispatch_pending(fr=fr, now=now, deliver=fail)
        now += timedelta(seconds=400)   # past any backoff
    assert stats(fr=fr) == {"pending": 0, "published": 0, "dead": 1}
    assert any(entry[0] == "error" for entry in fr.logs)  # loud
    # not-due rows are NOT retried early: fresh emit, one failing attempt,
    # immediate second dispatch skips it
    emit(ev("evt_backoff"), fr=fr)
    dispatch_pending(fr=fr, now=now, deliver=fail)
    summary = dispatch_pending(fr=fr, now=now, deliver=fail)
    assert summary["failed_retryable"] == 0  # still backing off
    # operator requeue -> delivered next cycle
    assert requeue_dead("evt_dl", fr=fr) is True
    assert requeue_dead("evt_dl", fr=fr) is False  # not dead anymore
    ok = []
    dispatch_pending(fr=fr, now=now + timedelta(seconds=400),
                     deliver=lambda r: ok.append(r.event_id))
    assert "evt_dl" in ok


def test_build_deliver_fail_closed():
    fr = fake_frappe.make_frappe(conf={})
    try:
        build_deliver(fr=fr)
        assert False
    except OutboxNotWired as e:
        assert "livery_ce_webhook_url" in str(e)


def test_build_deliver_signs_real_envelope():
    fr = fake_frappe.make_frappe(conf=CONF)
    deliver = build_deliver(fr=fr)
    captured = {}

    def transport(url, headers, body):
        captured.update(url=url, headers=headers, body=body)
        return 200

    # rebind transport: webhook_deliver takes it at build time, so rebuild
    from livery_core.adapters.outbox import webhook_deliver
    deliver = webhook_deliver("https://ce.example/webhooks/liveryos",
                              "whsec", transport=transport)
    emit(ev("evt_sig"), fr=fr)
    dispatch_pending(fr=fr, now=NOW, deliver=deliver)
    import hashlib, hmac, json
    sig = hmac.new(b"whsec", captured["body"], hashlib.sha256).hexdigest()
    assert captured["headers"]["X-LiveryOS-Signature"] == f"sha256={sig}"
    assert json.loads(captured["body"])["event_id"] == "evt_sig"


# --- bi-directional partner sync --------------------------------------------

def test_farm_in_bills_each_currency_to_its_own_customer():
    fr = fake_frappe.make_frappe(conf={**CONF, "livery_farm_in_customers":
                                       {"EUR": "Concierge Engine (EUR)"}})
    eur = partner_sync.sync_farm_in_booking(
        booking_id="bk_eur", tenant="lisboa_prime", quote_id="q", amount_minor=9500,
        currency="EUR", fr=fr)
    ngn = partner_sync.sync_farm_in_booking(
        booking_id="bk_ngn", tenant="lagos_vip", quote_id="q", amount_minor=4500000,
        currency="NGN", fr=fr)
    so_eur = fr.get_doc("Sales Order", eur["sales_order"])
    so_ngn = fr.get_doc("Sales Order", ngn["sales_order"])
    assert (so_eur.customer, so_eur.currency) == ("Concierge Engine (EUR)", "EUR")
    assert so_ngn.customer == "Concierge Engine (farm-in)"


def test_farm_in_books_a_tenant_under_its_own_company_with_addresses():
    fr = fake_frappe.make_frappe(conf={**CONF, "livery_tenant_companies":
                                       {"lisboa_prime": "Lisboa Prime Lda"}})
    pt = partner_sync.sync_farm_in_booking(
        booking_id="bk_pt", tenant="lisboa_prime", quote_id="q", amount_minor=9500,
        currency="EUR", pickup_address="Aeroporto de Lisboa (LIS)",
        dropoff_address="Avenida da Liberdade 185, Lisboa", fr=fr)
    ng = partner_sync.sync_farm_in_booking(
        booking_id="bk_ng", tenant="lagos_vip", quote_id="q", amount_minor=4500000,
        currency="NGN", fr=fr)
    assert fr.get_doc("Sales Order", pt["sales_order"]).company == "Lisboa Prime Lda"
    assert getattr(fr.get_doc("Sales Order", ng["sales_order"]), "company", None) is None
    ride = fr.get_doc("Livery Ride", pt["ride"])
    assert ride.pickup_address == "Aeroporto de Lisboa (LIS)"
    assert ride.dropoff_address == "Avenida da Liberdade 185, Lisboa"


def test_farm_in_creates_erpnext_records_idempotently():
    fr = fake_frappe.make_frappe(conf=CONF)
    r1 = partner_sync.sync_farm_in_booking(
        booking_id="bk_1", tenant="lisboa_prime", quote_id="q_1",
        amount_minor=2450, currency="EUR", correlation_id="sr-1", fr=fr)
    assert r1["created"] is True
    ride = fr.get_doc("Livery Ride", r1["ride"])
    assert ride.direction == "farm_in" and ride.quoted_minor == 2450
    assert ride.livery_booking_id == "bk_1"
    so = fr.get_doc("Sales Order", ride.sales_order)
    assert so.livery_booking_id == "bk_1" and so.items[0]["rate"] == 24.5
    # CE retry replays, never duplicates
    r2 = partner_sync.sync_farm_in_booking(
        booking_id="bk_1", tenant="lisboa_prime", quote_id="q_1",
        amount_minor=2450, currency="EUR", fr=fr)
    assert r2["created"] is False and r2["ride"] == r1["ride"]


def test_farm_in_fail_closed_without_masters():
    fr = fake_frappe.make_frappe(conf={"livery_farm_in_customer": ""})
    try:
        partner_sync.sync_farm_in_booking(
            booking_id="bk_x", tenant="t", quote_id="q", amount_minor=1,
            currency="EUR", fr=fr)
        assert False
    except SyncNotConfigured:
        pass


def test_ops_assign_and_settle_walk_the_ride():
    fr = fake_frappe.make_frappe(conf=CONF)
    partner_sync.sync_farm_in_booking(
        booking_id="bk_2", tenant="lisboa_prime", quote_id="q_2",
        amount_minor=2450, currency="EUR", fr=fr)
    a = partner_sync.apply_ops_assign(booking_id="bk_2",
                                      driver_id="drv_1",
                                      vehicle_plate="PT-00-PR", fr=fr)
    assert a["status"] == "ASSIGNED"
    s = partner_sync.apply_ops_settle(booking_id="bk_2",
                                      invoice_id="inv_1", fr=fr)
    assert s["status"] == "INVOICED"
    assert s["path"] == ["EN_ROUTE", "AT_PICKUP", "IN_PROGRESS",
                         "COMPLETED", "INVOICED"]
    ride = fr.get_doc("Livery Ride", s["ride"])
    assert ride.livery_invoice_id == "inv_1" and ride.driver == "drv_1"
    # settle without a synced ride is a loud miss, not a silent skip
    try:
        partner_sync.apply_ops_settle(booking_id="bk_missing",
                                      invoice_id="inv_x", fr=fr)
        assert False
    except LookupError:
        pass
