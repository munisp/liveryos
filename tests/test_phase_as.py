import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_frappe  # noqa: E402
from livery_core.api import lost_found_api, payout_api  # noqa: E402
from livery_core.funds.payouts import PayoutError  # noqa: E402


def _fr():
    return fake_frappe.make_frappe()


LINES = json.dumps([
    {"ride_id": "R-1", "driver_id": "drv-1", "amount_minor": 4000,
     "currency": "EUR", "earned_at": "2026-12-03T12:00:00+00:00"},
    {"ride_id": "R-2", "driver_id": "drv-1", "amount_minor": 2500,
     "currency": "EUR", "earned_at": "2026-12-04T12:00:00+00:00"},
    {"ride_id": "R-3", "driver_id": "drv-1", "amount_minor": 90000,
     "currency": "NGN", "earned_at": "2026-12-04T13:00:00+00:00"},
])

P_START = "2026-12-01T00:00:00+00:00"
P_END = "2026-12-07T23:59:59+00:00"


def test_create_batches_idempotent_and_per_currency():
    fr = _fr()
    r1 = payout_api.create_batches("lisboa_prime", P_START, P_END, LINES, fr=fr)
    assert len(r1["created"]) == 2                      # EUR + NGN cards
    r2 = payout_api.create_batches("lisboa_prime", P_START, P_END, LINES, fr=fr)
    assert not r2["created"] and len(r2["existing"]) == 2
    assert len(fr.get_all("Livery Payout Batch", filters={})) == 2


def test_create_batches_refuses_negative_net_driver_only():
    fr = _fr()
    lines = json.dumps(json.loads(LINES) + [
        {"ride_id": "R-9", "driver_id": "drv-2", "amount_minor": 1000,
         "currency": "EUR", "earned_at": "2026-12-04T12:00:00+00:00"},
        {"ride_id": "R-9", "driver_id": "drv-2", "amount_minor": -5000,
         "currency": "EUR", "earned_at": "2026-12-05T12:00:00+00:00",
         "kind": "reversal"},
    ])
    res = payout_api.create_batches("lisboa_prime", P_START, P_END, lines, fr=fr)
    assert len(res["created"]) == 2                     # drv-1 unaffected
    assert res["refused"][0]["driver_id"] == "drv-2"
    assert "never auto-pay negative" in res["refused"][0]["reason"]


def test_transition_graph_and_my_batches():
    fr = _fr()
    payout_api.create_batches("lisboa_prime", P_START, P_END, LINES, fr=fr)
    batch_id = payout_api.my_batches("drv-1", fr=fr)[0]["batch_id"]
    with pytest.raises(PayoutError, match="illegal"):
        payout_api.transition_batch(batch_id, "PAID", fr=fr)   # must approve
    payout_api.transition_batch(batch_id, "APPROVED", fr=fr)
    payout_api.transition_batch(batch_id, "PAID", fr=fr)
    batches = {b["batch_id"]: b for b in payout_api.my_batches("drv-1", fr=fr)}
    assert batches[batch_id]["status"] == "PAID"
    currencies = {b["currency"] for b in batches.values()}
    assert currencies == {"EUR", "NGN"}                 # never blended


def test_lost_found_report_idempotent_and_suggest():
    fr = _fr()
    kw = dict(tenant="lisboa_prime", ride="R-1", reporter="passenger",
              description="black leather wallet", contact="pax@x.com", fr=fr)
    r1 = lost_found_api.report_case(status="LOST", **kw)
    r2 = lost_found_api.report_case(status="LOST", **kw)
    assert r1["created"] and not r2["created"]
    assert r1["case_id"] == r2["case_id"]
    # driver finds a wallet on the same ride
    lost_found_api.report_case(tenant="lisboa_prime", ride="R-1",
                               reporter="driver", status="FOUND",
                               description="black wallet with cards",
                               contact="", fr=fr)
    hits = lost_found_api.suggest(r1["case_id"], threshold=0.4, fr=fr)
    assert hits and hits[0]["description"] == "black wallet with cards"
    # suggest NEVER sets matched_case — human confirms
    doc = fr.get_doc("Livery Lost Found", r1["case_id"])
    assert not doc.matched_case
