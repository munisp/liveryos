"""Generate the Python-produced half of contracts/ce-liveryos/.

Writes webhook envelopes (signed exactly as adapters/outbox.webhook_deliver
signs them), quote responses (built via bridge.partner_api on a real
rate-engine Quote) and triage responses into BOTH repos' contracts dirs.
Run after a deliberate contract change; normal CI only verifies.
"""

import hashlib
import hmac
import io
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, "/mnt/agents/output/liveryos/apps/livery_core")

from livery_core.adapters.outbox import OutboxRow, webhook_deliver
from livery_core.bridge.partner_api import (build_quote_response,
                                            build_triage_response)
from livery_core.rate_engine.engine import (Quote, QuoteContext)

CE_DIR = Path("/mnt/agents/output/concierge-engine/contracts/ce-liveryos")
LIVERY_DIR = Path("/mnt/agents/output/liveryos/contracts/ce-liveryos")

WEBHOOK_SECRET = "contract-test-webhook-secret"  # test-only, never a real secret
PICKUP_PT = datetime(2026, 12, 12, 9, 30, tzinfo=timezone.utc)


def capture_delivery(row, secret=WEBHOOK_SECRET):
    """Run the REAL outbox deliver() against a capture transport and return
    (raw_body, signature_header) exactly as CE would receive them."""
    captured = {}

    def transport(url, headers, body):
        captured["body"] = body.decode()
        captured["sig"] = headers["X-LiveryOS-Signature"]
        return 200

    webhook_deliver("https://ce.example/webhooks/liveryos", secret,
                    transport=transport)(row)
    return captured["body"], captured["sig"]


def write(name, fixture):
    for base in (CE_DIR, LIVERY_DIR):
        p = base / name
        p.write_text(json.dumps(fixture, indent=2) + "\n")
    print("wrote", name)


def webhook_fixtures():
    rows = [
        OutboxRow(
            event_id="evt-00000000-0000-4000-8000-000000000001",
            type="booking.created", tenant="lisboa_prime",
            occurred_at=datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc),
            payload={"booking_id": "bk_0001", "quote_id": "q_0001",
                     "amount_minor": 2450, "currency": "EUR"}),
        OutboxRow(
            event_id="evt-00000000-0000-4000-8000-000000000002",
            type="trip.assigned", tenant="lisboa_prime",
            occurred_at=datetime(2026, 12, 11, 12, 5, 0, tzinfo=timezone.utc),
            payload={"booking_id": "bk_0001", "driver_id": "drv_0042",
                     "vehicle_plate": "12-AB-34"}),
        OutboxRow(
            event_id="evt-00000000-0000-4000-8000-000000000003",
            type="invoice.paid", tenant="lagos_vip",
            occurred_at=datetime(2026, 12, 11, 13, 0, 0, tzinfo=timezone.utc),
            payload={"invoice_id": "inv_0007", "amount_minor": 1850000,
                     "currency": "NGN"}),
    ]
    names = ["webhook_booking_created.json", "webhook_trip_assigned.json",
             "webhook_invoice_paid_ng.json"]
    for name, row in zip(names, rows):
        body, sig = capture_delivery(row)
        # self-check: the fixture signature must be the HMAC of the raw body
        expect = "sha256=" + hmac.new(
            WEBHOOK_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
        assert sig == expect, f"HMAC self-check failed for {name}"
        write(name, {
            "note": "LiveryOS outbox -> CE webhook (Python-signed; CE "
                    "Receiver.Verify must accept; topic in CE allowlist)",
            "secret": WEBHOOK_SECRET, "body": body, "signature": sig})


def quote_fixtures():
    ctx = QuoteContext(
        tenant="lisboa_prime", currency="EUR", service_class="executive",
        base_minor=2450, pickup_at=PICKUP_PT,
        pickup_lat=38.7091, pickup_lng=-9.1403, lead_minutes=1320)
    quote = Quote(ctx=ctx, base_minor=2450, final_minor=2450)
    body = json.dumps(build_quote_response(
        quote, quote_id="q_0001", currency="EUR",
        expires_at=PICKUP_PT - timedelta(minutes=15)),
        separators=(",", ":"))
    write("quote_response_pt.json", {
        "note": "LiveryOS -> CE quote response (rate engine; CE "
                "RequestQuote must accept and re-check currency)",
        "body": body})

    ctx_ng = QuoteContext(
        tenant="lagos_vip", currency="NGN", service_class="executive",
        base_minor=1850000, pickup_at=datetime(2026, 12, 12, 18, 0,
                                               tzinfo=timezone.utc),
        pickup_lat=6.4281, pickup_lng=3.4216, lead_minutes=900)
    quote_ng = Quote(ctx=ctx_ng, base_minor=1850000, final_minor=1850000)
    body_ng = json.dumps(build_quote_response(
        quote_ng, quote_id="q_0002", currency="NGN",
        expires_at=datetime(2026, 12, 12, 17, 45, tzinfo=timezone.utc)),
        separators=(",", ":"))
    write("quote_response_ng.json", {
        "note": "LiveryOS -> CE quote response (NG market, NGN minor "
                "units; CE RequestQuote must accept for NG clients)",
        "body": body_ng})


def triage_fixtures():
    auto = json.dumps(build_triage_response(
        intent="book_ride", complexity=1, action="auto_quote",
        engine="jev", confidence=0.93), separators=(",", ":"))
    write("triage_response_auto.json", {
        "note": "LiveryOS Jev -> CE triage response (engine=jev, "
                "confidence>=threshold routes auto)",
        "body": auto})
    fallback = json.dumps(build_triage_response(
        intent="book_ride", complexity=2, action="auto_quote",
        engine="fallback-rules", confidence=None), separators=(",", ":"))
    write("triage_response_fallback.json", {
        "note": "LiveryOS fallback -> CE triage response (confidence=null; "
                "CE must NEVER auto-route on fallback provenance)",
        "body": fallback})


if __name__ == "__main__":
    CE_DIR.mkdir(parents=True, exist_ok=True)
    LIVERY_DIR.mkdir(parents=True, exist_ok=True)
    webhook_fixtures()
    quote_fixtures()
    triage_fixtures()
