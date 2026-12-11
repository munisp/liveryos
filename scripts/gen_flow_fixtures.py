"""Generate lifecycle event-sequence fixtures for contracts/ce-liveryos/.

Unlike the standalone webhook envelopes (synthetic OutboxRows), these
fixtures capture a REAL PartnerFlow lifecycle end to end: quote -> booking
-> trip.assigned -> invoice.paid, with every outbox row signed by the real
adapters/outbox.webhook_deliver. CE's Go tests replay the sequence through
the real Receiver (verify, dedupe, tamper-refuse); LiveryOS tests
regenerate it byte-for-byte. Deterministic: uuid5 ids + fixed clock.

Run after a deliberate contract change; normal CI only verifies.
"""

import hashlib
import hmac
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, "/mnt/agents/output/liveryos/apps/livery_core")

from livery_core.adapters.outbox import webhook_deliver  # noqa: E402
from livery_core.bridge import (Estimation, InMemoryBookingStore,  # noqa: E402
                                InMemoryQuoteStore, PartnerFlow)
from livery_core.funds.idempotency import (IdempotencyGuard,  # noqa: E402
                                           InMemoryIdemStore)

CE_DIR = Path("/mnt/agents/output/concierge-engine/contracts/ce-liveryos")
LIVERY_DIR = Path("/mnt/agents/output/liveryos/contracts/ce-liveryos")

WEBHOOK_SECRET = "contract-test-webhook-secret"  # test-only, never real
NOW = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)

SCENARIOS = {
    "flow_pt_sequence.json": {
        "tenant": "lisboa_prime", "market": "PT", "est_base": 2450,
        "quote_body": {
            "pickup": "R. Augusta 120, Lisboa",
            "dropoff": "Aeroporto Humberto Delgado",
            "pickup_at": "2026-12-12T09:30:00Z",
            "passengers": 2, "service_type": "transport",
            "currency": "EUR",
            "correlation_id": "sr_00000000-0000-4000-8000-000000000001",
        },
        "idempotency_key": "idem-00000000-0000-4000-8000-000000000001",
        "driver_id": "drv_0042", "vehicle_plate": "12-AB-34",
        "invoice_id": "inv_0001",
    },
    "flow_ng_sequence.json": {
        "tenant": "lagos_vip", "market": "NG", "est_base": 1850000,
        "quote_body": {
            "pickup": "MMIA, Ikeja", "dropoff": "Eko Hotel, VI",
            "pickup_at": "2026-12-12T09:30:00Z",
            "passengers": 2, "service_type": "transport",
            "currency": "NGN",
            "correlation_id": "sr_00000000-0000-4000-8000-000000000002",
        },
        "idempotency_key": "idem-00000000-0000-4000-8000-000000000002",
        "driver_id": "drv_ng7", "vehicle_plate": "LAG-221-KJ",
        "invoice_id": "inv_ng1",
    },
}


def run_scenario(s):
    """Drive the real flow; capture (raw_body, signature) per event."""
    outbox = []
    flow = PartnerFlow(
        estimator=lambda pickup, dropoff: Estimation(
            base_minor=s["est_base"], pickup_lat=0.0, pickup_lng=0.0),
        guard=IdempotencyGuard(InMemoryIdemStore()),
        quote_store=InMemoryQuoteStore(),
        booking_store=InMemoryBookingStore(),
        outbox_sink=outbox.append)
    t, m = s["tenant"], s["market"]

    quote = flow.request_quote(s["quote_body"], tenant=t, market=m,
                               rules=[], now=NOW)
    booking = flow.create_booking(
        {"quote_id": quote["quote_id"],
         "correlation_id": s["quote_body"]["correlation_id"]},
        tenant=t, market=m, idempotency_key=s["idempotency_key"], now=NOW)
    flow.assign_trip(tenant=t, booking_id=booking["booking_id"],
                     driver_id=s["driver_id"],
                     vehicle_plate=s["vehicle_plate"], now=NOW)
    flow.record_invoice_paid(tenant=t, booking_id=booking["booking_id"],
                             invoice_id=s["invoice_id"], now=NOW)

    events = []
    for row in outbox:
        captured = {}

        def transport(url, headers, body):
            captured["body"] = body.decode()
            captured["sig"] = headers["X-LiveryOS-Signature"]
            return 200

        webhook_deliver("https://ce.example/webhooks/liveryos",
                        WEBHOOK_SECRET, transport=transport)(row)
        body, sig = captured["body"], captured["sig"]
        # self-check: signature must be the HMAC of the raw body
        expect = "sha256=" + hmac.new(
            WEBHOOK_SECRET.encode(), body.encode(), hashlib.sha256
        ).hexdigest()
        assert sig == expect, f"self-check failed for {row.type}"
        events.append({"type": row.type, "body": body, "signature": sig})

    assert [e["type"] for e in events] == [
        "booking.created", "trip.assigned", "invoice.paid"]
    return {
        "secret": WEBHOOK_SECRET,
        "tenant": t,
        "quote_request": s["quote_body"],
        "idempotency_key": s["idempotency_key"],
        "quote_response": quote,
        "booking_request": {"quote_id": quote["quote_id"],
                            "correlation_id":
                                s["quote_body"]["correlation_id"]},
        "booking_response": booking,
        "events": events,
    }


def main():
    for name, scenario in SCENARIOS.items():
        fixture = run_scenario(scenario)
        for base in (CE_DIR, LIVERY_DIR):
            p = base / name
            p.write_text(json.dumps(fixture, indent=2) + "\n")
        print("wrote", name)


if __name__ == "__main__":
    main()
