"""Cross-repo contract tests: the fixtures under contracts/ce-liveryos/ are
checked into BOTH repos (LiveryOS and concierge-engine). Go-produced
fixtures (quote/booking/triage requests) are consumed here; Python-produced
fixtures (signed webhook envelopes, quote/triage responses) are verified
here byte-for-byte and consumed by CE's contract_test.go. A wire-format
change must break one repo's CI — that is the point of the pack.
"""

import hashlib
import hmac
import json
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.adapters.events import (  # noqa: E402
    incident_reported,
    partnerlead_submitted,
)
from livery_core.adapters.outbox import OutboxRow, webhook_deliver  # noqa: E402


def _row(ev) -> OutboxRow:
    return OutboxRow(event_id=ev.event_id, type=ev.type, tenant=ev.tenant,
                     payload=ev.payload, occurred_at=ev.occurred_at)
from livery_core.bridge.partner_api import (  # noqa: E402
    PartnerApiError,
    build_quote_response,
    build_triage_response,
    validate_booking_request,
    validate_quote_request,
    validate_triage_request,
)
from livery_core.rate_engine.engine import Quote, QuoteContext  # noqa: E402

FIXTURES = Path(__file__).resolve().parent.parent / "contracts" / "ce-liveryos"


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


# --- Python-produced fixtures: recompute from the REAL code paths and
# --- compare byte-for-byte. Drift here = a breaking change to CE. ---

def test_webhook_signatures_recompute_from_outbox():
    rows = {
        "webhook_booking_created.json": OutboxRow(
            event_id="evt-00000000-0000-4000-8000-000000000001",
            type="booking.created", tenant="lisboa_prime",
            occurred_at=datetime(2026, 12, 11, 12, 0, 0,
                                 tzinfo=timezone.utc),
            payload={"booking_id": "bk_0001", "quote_id": "q_0001",
                     "amount_minor": 2450, "currency": "EUR"}),
        "webhook_trip_assigned.json": OutboxRow(
            event_id="evt-00000000-0000-4000-8000-000000000002",
            type="trip.assigned", tenant="lisboa_prime",
            occurred_at=datetime(2026, 12, 11, 12, 5, 0,
                                 tzinfo=timezone.utc),
            payload={"booking_id": "bk_0001", "driver_id": "drv_0042",
                     "vehicle_plate": "12-AB-34"}),
        "webhook_invoice_paid_ng.json": OutboxRow(
            event_id="evt-00000000-0000-4000-8000-000000000003",
            type="invoice.paid", tenant="lagos_vip",
            occurred_at=datetime(2026, 12, 11, 13, 0, 0,
                                 tzinfo=timezone.utc),
            payload={"invoice_id": "inv_0007", "amount_minor": 1850000,
                     "currency": "NGN"}),
        # Phase BF reverse seam — built from the REAL factories so a
        # payload-shape drift breaks this repo's CI before CE's.
        "webhook_incident_reported.json": _row(incident_reported(
            "lisboa_prime", case_id="lf_0042", ride="ride-0091",
            reporter="driver", status="LOST",
            description="black leather wallet left in rear seat",
            booking_id="bk_0001",
            occurred_at=datetime(2026, 12, 11, 14, 0, 0,
                                 tzinfo=timezone.utc))),
        "webhook_partnerlead_submitted.json": _row(partnerlead_submitted(
            "lagos_vip", application_id="pfa_000000000001",
            fleet_name="Lagos Executive Rides", contact_name="Adaeze Okafor",
            phone="+2348012345678", email="", market="NG", fleet_size=12,
            notes="airport corridor focus",
            occurred_at=datetime(2026, 12, 11, 14, 30, 0,
                                 tzinfo=timezone.utc))),
    }
    for name, row in rows.items():
        f = fixture(name)
        captured = {}

        def transport(url, headers, body):
            captured["body"] = body.decode()
            captured["sig"] = headers["X-LiveryOS-Signature"]
            return 200

        webhook_deliver("https://ce.example/webhooks/liveryos",
                        f["secret"], transport=transport)(row)
        assert captured["body"] == f["body"], f"{name} body drifted"
        assert captured["sig"] == f["signature"], f"{name} signature drifted"
        # and the signature genuinely binds the raw body
        expect = "sha256=" + hmac.new(
            f["secret"].encode(), f["body"].encode(),
            hashlib.sha256).hexdigest()
        assert expect == f["signature"]


def test_quote_responses_recompute_from_rate_engine():
    pt = fixture("quote_response_pt.json")
    ctx = QuoteContext(
        tenant="lisboa_prime", currency="EUR", service_class="executive",
        base_minor=2450, pickup_at=datetime(2026, 12, 12, 9, 30,
                                            tzinfo=timezone.utc),
        pickup_lat=38.7091, pickup_lng=-9.1403, lead_minutes=1320)
    rebuilt = json.dumps(build_quote_response(
        Quote(ctx=ctx, base_minor=2450, final_minor=2450),
        quote_id="q_0001", currency="EUR",
        expires_at=datetime(2026, 12, 12, 9, 15, tzinfo=timezone.utc)),
        separators=(",", ":"))
    assert rebuilt == pt["body"]

    ng = fixture("quote_response_ng.json")
    ctx_ng = QuoteContext(
        tenant="lagos_vip", currency="NGN", service_class="executive",
        base_minor=1850000,
        pickup_at=datetime(2026, 12, 12, 18, 0, tzinfo=timezone.utc),
        pickup_lat=6.4281, pickup_lng=3.4216, lead_minutes=900)
    rebuilt_ng = json.dumps(build_quote_response(
        Quote(ctx=ctx_ng, base_minor=1850000, final_minor=1850000),
        quote_id="q_0002", currency="NGN",
        expires_at=datetime(2026, 12, 12, 17, 45, tzinfo=timezone.utc)),
        separators=(",", ":"))
    assert rebuilt_ng == ng["body"]


def test_triage_responses_recompute():
    auto = fixture("triage_response_auto.json")
    assert json.dumps(build_triage_response(
        intent="book_ride", complexity=1, action="auto_quote",
        engine="jev", confidence=0.93), separators=(",", ":")) == auto["body"]
    fb = fixture("triage_response_fallback.json")
    assert json.dumps(build_triage_response(
        intent="book_ride", complexity=2, action="auto_quote",
        engine="fallback-rules", confidence=None),
        separators=(",", ":")) == fb["body"]
    # fallback provenance must never carry a confidence score
    assert json.loads(fb["body"])["confidence"] is None
    with pytest.raises(PartnerApiError, match="must not carry"):
        build_triage_response(intent="book_ride", complexity=1,
                              action="auto_quote", engine="fallback-rules",
                              confidence=0.5)


# --- Go-produced fixtures: CE's client marshaled these; LiveryOS intake
# --- must accept them and enforce the mirrored rules. ---

def test_go_quote_request_validates_pt():
    f = fixture("quote_request_pt.json")
    body = json.loads(f["body"])
    out = validate_quote_request(body, tenant_market="PT")
    assert out["currency"] == "EUR"
    assert out["passengers"] == 2
    assert out["service_type"] == "transport"
    assert out["correlation_id"] == \
        "sr_00000000-0000-4000-8000-000000000001"
    assert out["pickup_at"].tzinfo is not None


def test_go_quote_request_currency_fence_holds():
    body = json.loads(fixture("quote_request_pt.json")["body"])
    # EUR request against an NG tenant must be refused, never converted
    with pytest.raises(PartnerApiError, match="fenced"):
        validate_quote_request(body, tenant_market="NG")
    drifted = dict(body, currency="NGN")
    with pytest.raises(PartnerApiError, match="fenced"):
        validate_quote_request(drifted, tenant_market="PT")
    with pytest.raises(PartnerApiError, match="positive"):
        validate_quote_request(dict(body, passengers=0),
                               tenant_market="PT")
    with pytest.raises(PartnerApiError, match="not farmable"):
        validate_quote_request(dict(body, service_type="spa"),
                               tenant_market="PT")
    with pytest.raises(PartnerApiError, match="timezone-aware"):
        validate_quote_request(
            dict(body, pickup_at="2026-12-12T09:30:00"), tenant_market="PT")


def test_go_booking_request_validates():
    f = fixture("booking_request.json")
    body = json.loads(f["body"])
    out = validate_booking_request(
        body, idempotency_key=f["idempotency_key"])
    assert out["quote_id"] == "q_0001"
    assert out["idempotency_key"] == f["idempotency_key"]
    # the key travels in the header — missing header refuses, body key
    # does not substitute
    with pytest.raises(PartnerApiError, match="[Ii]dempotency"):
        validate_booking_request(body, idempotency_key=None)
    with pytest.raises(PartnerApiError, match="quote"):
        validate_booking_request(dict(body, quote_id=""),
                                 idempotency_key=f["idempotency_key"])


def test_go_triage_request_validates():
    f = fixture("triage_request.json")
    body = json.loads(f["body"])
    out = validate_triage_request(body)
    assert out["channel"] == "whatsapp"
    assert out["message_ref"].startswith("sha256:")
    assert len(out["message_ref"]) == 71
    with pytest.raises(PartnerApiError, match="channel"):
        validate_triage_request(dict(body, channel="sms"))
    # a raw message where the digest belongs must be refused
    with pytest.raises(PartnerApiError, match="sha256"):
        validate_triage_request(
            dict(body, message_ref="bom dia, preciso de um carro"))


def test_quote_response_refuses_unbookable_amounts():
    ctx = QuoteContext(
        tenant="lisboa_prime", currency="EUR", service_class="standard",
        base_minor=0, pickup_at=datetime(2026, 12, 12, 9, 30,
                                         tzinfo=timezone.utc),
        pickup_lat=38.7, pickup_lng=-9.14, lead_minutes=60)
    with pytest.raises(PartnerApiError, match="non-positive"):
        build_quote_response(
            Quote(ctx=ctx, base_minor=0, final_minor=0),
            quote_id="q_bad", currency="EUR",
            expires_at=datetime(2026, 12, 12, 9, 15, tzinfo=timezone.utc))
