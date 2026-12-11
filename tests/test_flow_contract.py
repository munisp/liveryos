"""Flow-sequence contract tests (Phase AB).

contracts/ce-liveryos/flow_{pt,ng}_sequence.json capture a REAL
PartnerFlow lifecycle signed by the REAL outbox webhook_deliver. These
tests prove the checked-in fixtures are still byte-for-byte what the
current code produces (drift breaks CI here) and internally coherent;
CE's Go suite replays the same envelopes through its Receiver.
"""

import hashlib
import hmac
import importlib.util
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

FIXTURES = Path(__file__).resolve().parents[1] / "contracts" / "ce-liveryos"
GEN = Path(__file__).resolve().parents[1] / "scripts" / "gen_flow_fixtures.py"

spec = importlib.util.spec_from_file_location("gen_flow_fixtures", GEN)
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)


@pytest.fixture(params=["flow_pt_sequence.json", "flow_ng_sequence.json"])
def pair(request):
    name = request.param
    return json.loads((FIXTURES / name).read_text()), gen.run_scenario(
        gen.SCENARIOS[name])


def test_fixture_matches_regenerated_flow_byte_for_byte(pair):
    checked_in, regenerated = pair
    assert checked_in == regenerated, (
        "flow fixture drifted — if this was a deliberate contract change, "
        "re-run scripts/gen_flow_fixtures.py and commit both repos")


def test_event_signatures_recompute(pair):
    fixture, _ = pair
    for e in fixture["events"]:
        expect = "sha256=" + hmac.new(
            fixture["secret"].encode(), e["body"].encode(),
            hashlib.sha256).hexdigest()
        assert e["signature"] == expect


def test_sequence_envelope_and_coherence(pair):
    fixture, _ = pair
    events = [json.loads(e["body"]) for e in fixture["events"]]
    assert [e["type"] for e in events] == [
        "booking.created", "trip.assigned", "invoice.paid"]
    for e in events:
        assert set(e) == {"event_id", "type", "tenant", "occurred_at",
                          "payload"}
        assert e["event_id"].startswith("evt_")
        assert e["tenant"] == fixture["tenant"]
    booking_id = fixture["booking_response"]["booking_id"]
    assert events[0]["payload"]["booking_id"] == booking_id
    assert events[0]["payload"]["quote_id"] == \
        fixture["quote_response"]["quote_id"]
    assert events[1]["payload"]["booking_id"] == booking_id
    # money thread: invoice settles exactly the quoted amount, same currency
    assert events[2]["payload"]["booking_id"] == booking_id
    assert events[2]["payload"]["amount_minor"] == \
        fixture["quote_response"]["amount_minor"]
    assert events[2]["payload"]["currency"] == \
        fixture["quote_response"]["currency"]
    # distinct event ids (subscriber dedupe keys must not collide)
    assert len({e["event_id"] for e in events}) == 3
