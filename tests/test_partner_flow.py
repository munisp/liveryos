"""Partner booking lifecycle tests — the functional CE<->LiveryOS seam.

Covers quote -> booking -> trip.assigned -> invoice.paid with the honesty
rules: deterministic ids (retries re-find, never duplicate), invoice amount
from the STORED booking (never caller-supplied), currency fence, expiry,
and idempotency-guard semantics on the booking command.
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.bridge import (  # noqa: E402
    Estimation, InMemoryBookingStore, InMemoryQuoteStore, PartnerFlow,
    PartnerFlowError)
from livery_core.bridge.concierge_bridge import CE_EVENT_TOPICS  # noqa: E402
from livery_core.funds.idempotency import (  # noqa: E402
    IdempotencyGuard, InMemoryIdemStore)

NOW = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)

QUOTE_BODY_PT = {
    "pickup": "R. Augusta 120, Lisboa",
    "dropoff": "Aeroporto Humberto Delgado",
    "pickup_at": "2026-12-12T09:30:00Z",
    "passengers": 2,
    "service_type": "transport",
    "currency": "EUR",
    "correlation_id": "sr_00000000-0000-4000-8000-000000000001",
}
QUOTE_BODY_NG = dict(
    QUOTE_BODY_PT, pickup="MMIA, Ikeja", dropoff="Eko Hotel, VI",
    currency="NGN",
    correlation_id="sr_00000000-0000-4000-8000-000000000002")
IDEM = "idem-00000000-0000-4000-8000-000000000001"


def make_flow(est_base=2450):
    outbox = []
    flow = PartnerFlow(
        estimator=lambda pickup, dropoff: Estimation(
            base_minor=est_base, pickup_lat=38.7, pickup_lng=-9.14),
        guard=IdempotencyGuard(InMemoryIdemStore()),
        quote_store=InMemoryQuoteStore(),
        booking_store=InMemoryBookingStore(),
        outbox_sink=outbox.append)
    return flow, outbox


def book(flow, quote_id, corr="sr_00000000-0000-4000-8000-000000000001",
         tenant="lisboa_prime", market="PT", idem=IDEM, now=NOW):
    return flow.create_booking(
        {"quote_id": quote_id, "correlation_id": corr}, tenant=tenant,
        market=market, idempotency_key=idem, now=now)


def test_full_lifecycle_pt():
    flow, outbox = make_flow()
    q = flow.request_quote(QUOTE_BODY_PT, tenant="lisboa_prime", market="PT",
                           rules=[], now=NOW)
    assert q["amount_minor"] == 2450 and q["currency"] == "EUR"
    b = book(flow, q["quote_id"])
    assert b["status"] == "created" and b["booking_id"].startswith("bk_")
    a = flow.assign_trip(tenant="lisboa_prime",
                         booking_id=b["booking_id"], driver_id="drv_0042",
                         vehicle_plate="12-AB-34", now=NOW)
    assert a["status"] == "assigned"
    p = flow.record_invoice_paid(tenant="lisboa_prime",
                                 booking_id=b["booking_id"],
                                 invoice_id="inv_0001", now=NOW)
    assert p["amount_minor"] == 2450 and p["currency"] == "EUR"
    topics = [r.type for r in outbox]
    assert topics == ["booking.created", "trip.assigned", "invoice.paid"]
    assert set(topics) <= set(CE_EVENT_TOPICS)
    # outbox bodies match the CE contract (amount/currency present)
    assert outbox[0].payload == {
        "booking_id": b["booking_id"], "quote_id": q["quote_id"],
        "amount_minor": 2450, "currency": "EUR"}
    assert outbox[2].payload["invoice_id"] == "inv_0001"


def test_full_lifecycle_ng_in_ngn():
    flow, outbox = make_flow(est_base=1850000)
    q = flow.request_quote(QUOTE_BODY_NG, tenant="lagos_vip", market="NG",
                           rules=[], now=NOW)
    assert q["currency"] == "NGN" and q["amount_minor"] == 1850000
    b = book(flow, q["quote_id"],
             corr="sr_00000000-0000-4000-8000-000000000002",
             tenant="lagos_vip", market="NG",
             idem="idem-00000000-0000-4000-8000-000000000002")
    flow.assign_trip(tenant="lagos_vip", booking_id=b["booking_id"],
                     driver_id="drv_ng7", vehicle_plate="LAG-221-KJ",
                     now=NOW)
    p = flow.record_invoice_paid(tenant="lagos_vip",
                                 booking_id=b["booking_id"],
                                 invoice_id="inv_ng1", now=NOW)
    assert p["amount_minor"] == 1850000 and p["currency"] == "NGN"


def test_quote_retry_returns_same_quote():
    flow, _ = make_flow()
    q1 = flow.request_quote(QUOTE_BODY_PT, tenant="lisboa_prime",
                            market="PT", rules=[], now=NOW)
    q2 = flow.request_quote(QUOTE_BODY_PT, tenant="lisboa_prime",
                            market="PT", rules=[], now=NOW)
    assert q1 == q2


def test_booking_replay_returns_same_result_without_duplicate_event():
    flow, outbox = make_flow()
    q = flow.request_quote(QUOTE_BODY_PT, tenant="lisboa_prime",
                           market="PT", rules=[], now=NOW)
    b1 = book(flow, q["quote_id"])
    b2 = book(flow, q["quote_id"])  # CE retry, same idempotency key
    assert b1 == b2
    assert len(outbox) == 1  # exactly one booking.created


def test_booking_rejects_expired_unknown_and_cross_tenant_quotes():
    flow, _ = make_flow()
    q = flow.request_quote(QUOTE_BODY_PT, tenant="lisboa_prime",
                           market="PT", rules=[], now=NOW)
    with pytest.raises(PartnerFlowError, match="expired"):
        book(flow, q["quote_id"],
             now=NOW + timedelta(seconds=901))
    with pytest.raises(PartnerFlowError, match="unknown quote"):
        book(flow, "q_doesnotexist")
    with pytest.raises(PartnerFlowError, match="cross-tenant"):
        book(flow, q["quote_id"], tenant="lagos_vip", market="NG",
             idem="idem-other")


def test_booking_in_flight_conflict():
    flow, _ = make_flow()
    q = flow.request_quote(QUOTE_BODY_PT, tenant="lisboa_prime",
                           market="PT", rules=[], now=NOW)
    guard_key = f"partner-booking:lisboa_prime:{IDEM}"
    flow._guard.claim(guard_key)  # simulate an in-flight twin command
    with pytest.raises(PartnerFlowError, match="in flight"):
        book(flow, q["quote_id"])


def test_invoice_amount_never_caller_supplied():
    """record_invoice_paid takes NO amount parameter — the signature is
    the guarantee. Emitted amount must equal the stored booking amount."""
    flow, outbox = make_flow()
    q = flow.request_quote(QUOTE_BODY_PT, tenant="lisboa_prime",
                           market="PT", rules=[], now=NOW)
    b = book(flow, q["quote_id"])
    flow.assign_trip(tenant="lisboa_prime", booking_id=b["booking_id"],
                     driver_id="drv_0042", vehicle_plate="12-AB-34",
                     now=NOW)
    flow.record_invoice_paid(tenant="lisboa_prime",
                             booking_id=b["booking_id"],
                             invoice_id="inv_0001", now=NOW)
    assert outbox[-1].payload["amount_minor"] == q["amount_minor"]


def test_invoice_settle_requires_assigned_and_is_idempotent():
    flow, _ = make_flow()
    q = flow.request_quote(QUOTE_BODY_PT, tenant="lisboa_prime",
                           market="PT", rules=[], now=NOW)
    b = book(flow, q["quote_id"])
    with pytest.raises(PartnerFlowError, match="assigned"):
        flow.record_invoice_paid(tenant="lisboa_prime",
                                 booking_id=b["booking_id"],
                                 invoice_id="inv_0001", now=NOW)
    flow.assign_trip(tenant="lisboa_prime", booking_id=b["booking_id"],
                     driver_id="drv_0042", vehicle_plate="12-AB-34",
                     now=NOW)
    p1 = flow.record_invoice_paid(tenant="lisboa_prime",
                                  booking_id=b["booking_id"],
                                  invoice_id="inv_0001", now=NOW)
    p2 = flow.record_invoice_paid(tenant="lisboa_prime",
                                  booking_id=b["booking_id"],
                                  invoice_id="inv_0001", now=NOW)
    assert p1 == p2
    with pytest.raises(PartnerFlowError, match="already settled"):
        flow.record_invoice_paid(tenant="lisboa_prime",
                                 booking_id=b["booking_id"],
                                 invoice_id="inv_9999", now=NOW)


def test_reassignment_conflict_and_same_driver_replay():
    flow, _ = make_flow()
    q = flow.request_quote(QUOTE_BODY_PT, tenant="lisboa_prime",
                           market="PT", rules=[], now=NOW)
    b = book(flow, q["quote_id"])
    flow.assign_trip(tenant="lisboa_prime", booking_id=b["booking_id"],
                     driver_id="drv_0042", vehicle_plate="12-AB-34",
                     now=NOW)
    again = flow.assign_trip(tenant="lisboa_prime",
                             booking_id=b["booking_id"],
                             driver_id="drv_0042",
                             vehicle_plate="12-AB-34", now=NOW)
    assert again["driver_id"] == "drv_0042"
    with pytest.raises(PartnerFlowError, match="reassignment"):
        flow.assign_trip(tenant="lisboa_prime", booking_id=b["booking_id"],
                         driver_id="drv_9999", vehicle_plate="99-ZZ-99",
                         now=NOW)


def test_deterministic_ids_across_flows():
    """Two independent flows (e.g. two workers) derive identical ids from
    the same correlation data — retries are safe across processes."""
    flow1, _ = make_flow()
    flow2, _ = make_flow()
    q1 = flow1.request_quote(QUOTE_BODY_PT, tenant="lisboa_prime",
                             market="PT", rules=[], now=NOW)
    q2 = flow2.request_quote(QUOTE_BODY_PT, tenant="lisboa_prime",
                             market="PT", rules=[], now=NOW)
    assert q1["quote_id"] == q2["quote_id"]
    b1 = book(flow1, q1["quote_id"])
    b2 = book(flow2, q2["quote_id"])
    assert b1["booking_id"] == b2["booking_id"]
