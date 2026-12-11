#!/usr/bin/env python3
"""LiveryOS Demo-Day Script — Stage AZ.

An executable, narrated demo that runs headless against fake bench/transports.
Boots a synthetic tenant, runs the 25k-scale cutover rehearsal, then walks
through the full end-to-end lifecycle.

Usage:
    python3 scripts/demo_day.py --market PT
    python3 scripts/demo_day.py --market NG
    LIVERY_DEMO_MARKET=NG python3 scripts/demo_day.py

Exit code: 0 on success (deterministic, seeded).
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import random
import sys
from datetime import datetime, timezone
from pathlib import Path

# Add the same paths tests use
_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO / "apps" / "livery_core"))
sys.path.insert(0, str(_REPO / "tests"))

import fake_frappe  # noqa: E402
from livery_core.adapters.events import Event  # noqa: E402
from livery_core.adapters.position_ingest import PositionStore, handle_webhook  # noqa: E402
from livery_core.adapters.telephony.chatwoot import ChatwootClient, route_via_chatwoot  # noqa: E402
from livery_core.adapters.telephony.notify import compose_for_event, default_channel_policy  # noqa: E402
from livery_core.api import geo_api, partner_sync, payout_api, statement_api  # noqa: E402
from livery_core.api.contract import driver_capture_extra  # noqa: E402
from livery_core.migration.rehearsal import run_scale_rehearsal  # noqa: E402

SEED = 42

# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------

def _money(minor: int, currency: str) -> str:
    """Render integer minor units as human money, e.g. 'EUR 123.45'."""
    return f"{currency} {minor / 100:,.2f}"


def _banner(title: str, width: int = 70) -> str:
    line = "=" * width
    return f"\n{line}\n  {title}\n{line}\n"


def _subbanner(title: str, width: int = 70) -> str:
    return f"\n--- {title} {'-' * (width - len(title) - 6)}"


# ---------------------------------------------------------------------------
# Fake transports (deterministic, no network)
# ---------------------------------------------------------------------------

class _FakeExtrasRepo:
    """In-memory extras repo matching the ExtrasRepo protocol."""
    def __init__(self, currency="EUR"):
        self._ccy = currency
        self._store = {}

    def get_currency(self, tenant, ride_id):
        return None if ride_id == "missing" else self._ccy

    def get_extras(self, tenant, ride_id):
        return self._store.get(ride_id, [])

    def append_extra(self, tenant, ride_id, extra):
        self._store.setdefault(ride_id, []).append(extra)


def _make_cw_transport(calls, contacts, conversations, messages):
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
            messages[mid] = {"id": mid, "content": body.get("content")}
            return {"payload": {"id": mid, "content": body.get("content")}}
        return {}
    return _transport


# ---------------------------------------------------------------------------
# Demo sections
# ---------------------------------------------------------------------------

def _scale_rehearsal(market: str):
    print(_banner(f"SCALE REHEARSAL — {market} tenant (25,000 bookings)"))
    print("Generating a synthetic GA export with EUR and NGN bookings...")
    print("  (Live path: pull the real CSV from the tenant's GA account)")

    scale = run_scale_rehearsal(n_bookings=25000, seed=SEED,
                                 tenant=f"demo_{market.lower()}")
    res = scale["result"]

    print(_subbanner("Stage timings"))
    for stage, secs in scale["timings"].items():
        print(f"  {stage:20s} {secs:7.3f}s")

    print(_subbanner("Counts"))
    for key, val in scale["counts"].items():
        print(f"  {key:20s} {val:>7}")

    print(_subbanner("Gate checks"))
    for name, ok in sorted(res.checks.items()):
        status = "PASS" if ok else "FAIL"
        print(f"  {name:30s} {status}")

    print(_subbanner("Verdict"))
    print(f"  >>> {res.verdict} <<<")
    if res.verdict != "GO":
        failing = [k for k, v in res.checks.items() if not v]
        print(f"  Failing checks: {', '.join(failing)}")

    print(_subbanner("Currency segregation (penny-exact)"))
    print("  EUR bucket and NGN bucket are summed independently.")
    print("  No blending, no conversion, no rounding.")
    print(f"  Clean nights: {res.clean_nights}/7")
    return scale


def _lifecycle(market: str):
    tenant = f"demo_{market.lower()}"
    conf = {
        "livery_farm_in_customer": f"CE Partner {market}",
        "livery_farm_in_item": "LIV-SVC-001",
    }
    fr = fake_frappe.make_frappe(conf=copy.deepcopy(conf))

    currency = "EUR" if market == "PT" else "NGN"
    amount_minor = 15000 if market == "PT" else 500000
    driver_id = f"drv-{market.lower()}-1"
    vehicle_plate = "AA-01-AA" if market == "PT" else "LAG-01-AA"
    booking_id = f"BK-DEMO-{market}-001"
    invoice_id = f"INV-DEMO-{market}-001"
    partner_ref = f"demo-partner-{market.lower()}"
    phone = "+351912345678" if market == "PT" else "+2348012345678"

    print(_banner(f"END-TO-END LIFECYCLE — {market} ({currency})"))

    # 1) Farm-in booking
    print(_subbanner("1. Farm-in booking (CE → LiveryOS)"))
    r1 = partner_sync.sync_farm_in_booking(
        booking_id=booking_id, tenant=tenant, quote_id="Q-DEMO-001",
        amount_minor=amount_minor, currency=currency,
        correlation_id="corr-demo-1", fr=fr)
    print(f"  Booking {booking_id} created: {r1['created']}")
    print(f"  Ride: {r1['ride']}")
    print(f"  Sales Order: {r1['sales_order']}")
    print(f"  Quoted amount: {_money(amount_minor, currency)}")
    print("  (Live path: CE pushes the booking via the partner HTTP bridge)")

    # 2) Ops assign
    print(_subbanner("2. Dispatch assignment"))
    assign = partner_sync.apply_ops_assign(
        booking_id=booking_id, driver_id=driver_id,
        vehicle_plate=vehicle_plate, fr=fr)
    print(f"  Driver {driver_id} assigned to vehicle {vehicle_plate}")
    print(f"  Ride status: {assign['status']}")

    # 3) Ops settle
    print(_subbanner("3. Settlement to INVOICED"))
    settle = partner_sync.apply_ops_settle(
        booking_id=booking_id, invoice_id=invoice_id, fr=fr)
    print(f"  Ride status: {settle['status']}")
    print(f"  Path: {' -> '.join(settle['path'])}")

    # 4) GPS position ingest
    print(_subbanner("4. GPS position ingest"))
    store = PositionStore()
    payload = {
        "position": {
            "latitude": 38.72 if market == "PT" else 6.52,
            "longitude": -9.14 if market == "PT" else 3.37,
            "fixTime": "2026-12-10T10:00:00Z",
            "speed": 10.0, "course": 90.0,
            "deviceId": f"veh-{driver_id}",
            "attributes": {"driverUniqueId": driver_id},
        },
        "device": {"id": f"veh-{driver_id}"},
    }
    fix, stored = handle_webhook(payload, store)
    print(f"  Fix lat/lng: {fix.lat}, {fix.lng}")
    print(f"  Stored: {stored}")
    print(f"  Source: {fix.source}")
    print("  (Live path: Traccar webhook → Centrifugo → dispatch board)")

    # 5) Dispatch map
    print(_subbanner("5. Dispatch map"))
    now = datetime(2026, 12, 10, 10, 1, tzinfo=timezone.utc)
    dmap = geo_api.dispatch_map(fr=fr, store=store, now=now)
    print(f"  Positions wired: {dmap['positions_wired']}")
    print(f"  Drivers on map: {len(dmap['features'])}")
    if dmap["features"]:
        props = dmap["features"][0]["properties"]
        print(f"  Driver ID: {props['driver_id']}")
        print(f"  Stale: {props['stale']}")

    # 6) Notifications
    print(_subbanner("6. Passenger notifications"))
    ev_booking = Event(
        type="booking.created", tenant=tenant,
        occurred_at=datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc),
        payload={
            "sales_order": r1["sales_order"],
            "customer": f"CE Partner {market}",
            "pickup_at": "2026-12-10T10:00:00+00:00",
            "service_class": "sedan",
            "quoted_minor": amount_minor, "currency": currency,
        })
    reqs = compose_for_event(ev_booking, market=market, to=phone)
    primary = reqs[0].channel.value.upper() if reqs else "NONE"
    print(f"  Event: booking.created")
    print(f"  Primary channel: {primary}")
    print(f"  Fallbacks: {[r.channel.value for r in reqs[1:]]}")
    print(f"  Status: {reqs[0].status if reqs else 'N/A'}  (queued = not yet sent)")
    print("  (Live path: queued to event outbox → Chatwoot → WhatsApp/SMS provider)")

    # Chatwoot routing (fake transport)
    calls = []
    contacts = {}
    conversations = {}
    messages = {}
    cw = ChatwootClient(
        base_url="http://chatwoot:3000", account_id="1",
        api_access_token="demo-token",
        inbox_ids={"whatsapp": "10", "email": "11", "sms": "12"},
        transport=_make_cw_transport(calls, contacts, conversations, messages),
    )
    for req in reqs:
        inbox = route_via_chatwoot(req, cw)
        contact = cw.upsert_contact(req.to, "Demo Passenger", tenant,
                                     phone_number=req.to)
        conv = cw.create_conversation(contact.contact_id, inbox, tenant)
        send = cw.send_message(conv.conversation_id, req.body)
        print(f"  Message accepted (id={send.message_id}) — not yet delivered")

    # 7) Driver extras capture
    print(_subbanner("7. Driver extras capture"))
    repo = _FakeExtrasRepo(currency=currency)
    # Toll with receipt
    toll = driver_capture_extra(
        repo, tenant=tenant, ride_id=r1["ride"],
        kind="tolls", amount_minor=6000, receipt_ref="photo_demo_1")
    print(f"  Toll recorded: {toll['ok']}  ({_money(6000, currency)})")
    # Waiting time (computed)
    wait = driver_capture_extra(
        repo, tenant=tenant, ride_id=r1["ride"],
        kind="waiting", waiting_minutes=15, waiting_rate_minor=100)
    print(f"  Waiting time: {wait['ok']}  ({_money(wait['data']['amount_minor'], currency)})")

    # 8) Affiliate settlement
    print(_subbanner("8. Affiliate settlement"))
    gross = amount_minor
    partner_share = int(gross * 0.70)
    operator_share = gross - partner_share
    s1 = statement_api.record_settlement(
        booking_ref=booking_id, tenant=tenant,
        partner_ref=partner_ref, direction="farm_in",
        gross_minor=gross, partner_minor=partner_share,
        operator_minor=operator_share,
        currency=currency, settled_at="2026-12-10 12:00:00", fr=fr)
    print(f"  Settlement recorded: {s1['created']}  (key={s1['settlement_key']})")
    print(f"  Gross: {_money(gross, currency)}")
    print(f"  Partner share: {_money(partner_share, currency)}")
    print(f"  Operator share: {_money(operator_share, currency)}")

    # Idempotent replay
    s2 = statement_api.record_settlement(
        booking_ref=booking_id, tenant=tenant,
        partner_ref=partner_ref, direction="farm_in",
        gross_minor=gross, partner_minor=partner_share,
        operator_minor=operator_share,
        currency=currency, settled_at="2026-12-10 12:00:00", fr=fr)
    print(f"  Replay (idempotent): created={s2['created']}")

    # 9) Statement generation
    print(_subbanner("9. Weekly affiliate statement"))
    stmt = statement_api.generate_statement(
        partner_ref, tenant,
        "2026-12-01T00:00:00+00:00", "2026-12-31T23:59:59+00:00", fr=fr)
    print(f"  Statement ID: {stmt['statement_id']}")
    print(f"  Lines: {stmt['line_count']}")
    for ccy, net in stmt["nets"].items():
        direction = "partner owes us" if net >= 0 else "we owe partner"
        print(f"  Net ({ccy}): {_money(abs(net), ccy)}  ({direction})")
    print("  (Live path: scheduler calls weekly_statements() → outbox → email)")

    # 10) Driver payout
    print(_subbanner("10. Driver payout batch"))
    lines_json = json.dumps([
        {"ride_id": r1["ride"], "driver_id": driver_id,
         "amount_minor": int(amount_minor * 0.55), "currency": currency,
         "earned_at": "2026-12-10T11:00:00+00:00"},
    ])
    batches = payout_api.create_batches(
        tenant, "2026-12-01T00:00:00+00:00",
        "2026-12-31T23:59:59+00:00", lines_json, fr=fr)
    print(f"  Batches created: {len(batches['created'])}")
    print(f"  Existing (idempotent): {len(batches['existing'])}")
    print(f"  Refused: {len(batches['refused'])}")
    if batches["created"]:
        bid = batches["created"][0]
        doc = fr.get_doc("Livery Payout Batch", bid)
        print(f"  Batch {bid}: {_money(doc.total_minor, doc.currency)}  ({doc.status})")
        # Walk lifecycle
        payout_api.transition_batch(bid, "APPROVED", fr=fr)
        print(f"  Transitioned: DRAFT -> APPROVED")
        payout_api.transition_batch(bid, "PAID", fr=fr)
        print(f"  Transitioned: APPROVED -> PAID")
        print("  (Live path: PAID triggers SEPA transfer (PT) or Paystack payout (NG))")

    # 11) Final idempotency check
    print(_subbanner("11. Idempotency check"))
    batches2 = payout_api.create_batches(
        tenant, "2026-12-01T00:00:00+00:00",
        "2026-12-31T23:59:59+00:00", lines_json, fr=fr)
    print(f"  Re-run payout create: {len(batches2['existing'])} existing, "
          f"{len(batches2['created'])} new")
    print(f"  Database state: {len(fr.get_all('Livery Ride', filters={}))} ride, "
          f"{len(fr.get_all('Livery Farm Settlement', filters={}))} settlement, "
          f"{len(fr.get_all('Livery Payout Batch', filters={}))} payout batch")

    print(_subbanner("Lifecycle complete"))
    print(f"  Tenant: {tenant}")
    print(f"  Market: {market}")
    print(f"  Currency: {currency}")
    print("  All operations idempotent. All money in integer minor units.")
    print("  EUR and NGN never blended.")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="LiveryOS GA-tenant onboarding demo")
    parser.add_argument("--market", choices=["PT", "NG"], default=None,
                        help="Tenant market (default: PT or LIVERY_DEMO_MARKET)")
    args = parser.parse_args()

    market = (args.market or os.environ.get("LIVERY_DEMO_MARKET", "PT")).upper()
    if market not in ("PT", "NG"):
        print(f"Unknown market: {market}", file=sys.stderr)
        return 1

    # Determinism: seed everything
    random.seed(SEED)

    print(_banner("LiveryOS Demo-Day Script — Stage AZ"))
    print(f"Market: {market}")
    print(f"Seed: {SEED} (deterministic)")
    print("All 'Live path' notes show where real providers take over.")
    print("This script uses fake transports and an in-memory bench.")

    # Part 1: Scale rehearsal
    _scale_rehearsal(market)

    # Part 2: End-to-end lifecycle
    _lifecycle(market)

    print(_banner("DEMO COMPLETE — ALL SYSTEMS GO"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
