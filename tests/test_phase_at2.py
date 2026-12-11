import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_frappe  # noqa: E402
from livery_core.api import corporate_api, lost_found_api, payout_api  # noqa: E402


def _fr():
    return fake_frappe.make_frappe()


# --- payout pending queue ----------------------------------------------------

def test_pending_batches_feeds_review_console():
    fr = _fr()
    lines = ('[{"ride_id":"R-1","driver_id":"drv-1","amount_minor":4000,'
             '"currency":"EUR","earned_at":"2026-12-03T12:00:00+00:00"}]')
    payout_api.create_batches("lisboa_prime", "2026-12-01T00:00:00+00:00",
                              "2026-12-07T23:59:59+00:00", lines, fr=fr)
    pend = payout_api.pending_batches(fr=fr)
    assert len(pend) == 1 and pend[0]["status"] == "DRAFT"
    payout_api.transition_batch(pend[0]["batch_id"], "APPROVED", fr=fr)
    assert payout_api.pending_batches(fr=fr) == []
    approved = payout_api.pending_batches(fr=fr, status="APPROVED")
    assert len(approved) == 1


# --- lost & found human confirm ----------------------------------------------

def _case(fr, ride, reporter, status, desc):
    return lost_found_api.report_case(
        tenant="lisboa_prime", ride=ride, reporter=reporter, status=status,
        description=desc, fr=fr)["case_id"]


def test_confirm_match_walks_legal_paths_both_kinds():
    fr = _fr()
    lost = _case(fr, "R-1", "passenger", "LOST", "black wallet")
    found = _case(fr, "R-1", "driver", "FOUND", "black wallet with cards")
    lost_found_api.confirm_match(lost, found, fr=fr)
    a = fr.get_doc("Livery Lost Found", lost)
    b = fr.get_doc("Livery Lost Found", found)
    assert a.status == "MATCHED" and a.matched_case == found   # LOST→SEARCHING→MATCHED
    assert b.status == "MATCHED" and b.matched_case == lost    # FOUND→HELD→MATCHED


def test_confirm_match_refuses_same_kind_and_cross_tenant():
    fr = _fr()
    a = _case(fr, "R-1", "passenger", "LOST", "black wallet")
    b = _case(fr, "R-2", "passenger", "LOST", "brown wallet")
    with pytest.raises(ValueError, match="same-kind"):
        lost_found_api.confirm_match(a, b, fr=fr)
    c = lost_found_api.report_case(tenant="lagos_prime", ride="R-9",
                                   reporter="driver", status="FOUND",
                                   description="black wallet", fr=fr)["case_id"]
    with pytest.raises(ValueError, match="cross-tenant"):
        lost_found_api.confirm_match(a, c, fr=fr)


# --- corporate roster + invoices ----------------------------------------------

def test_roster_upsert_and_remove():
    fr = _fr()
    r1 = corporate_api.add_traveler("lisboa_prime", "Hotel Lisboa",
                                    "Ada Lovelace", "+351900000001", fr=fr)
    assert r1["created"]
    r2 = corporate_api.add_traveler("lisboa_prime", "Hotel Lisboa",
                                    "Ada L.", "+351900000001",
                                    notes="VIP", fr=fr)
    assert not r2["created"] and r2["updated"]
    ros = corporate_api.roster("Hotel Lisboa", fr=fr)
    assert len(ros) == 1 and ros[0]["full_name"] == "Ada L."
    assert ros[0]["notes"] == "VIP"
    corporate_api.remove_traveler(r1["traveler_key"], fr=fr)
    assert corporate_api.roster("Hotel Lisboa", fr=fr) == []


def test_invoices_honest_open_vs_paid():
    fr = _fr()
    fr.get_doc({"doctype": "Sales Invoice", "name": "INV-1",
                "customer": "Hotel Lisboa", "grand_total": 520.0,
                "outstanding_amount": 0.0, "currency": "EUR",
                "posting_date": "2026-12-01"}).insert()
    fr.get_doc({"doctype": "Sales Invoice", "name": "INV-2",
                "customer": "Hotel Lisboa", "grand_total": 300.0,
                "outstanding_amount": 300.0, "currency": "EUR",
                "posting_date": "2026-12-05"}).insert()
    fr.get_doc({"doctype": "Sales Invoice", "name": "INV-3",
                "customer": "Other Corp", "grand_total": 1.0,
                "outstanding_amount": 1.0, "currency": "NGN"}).insert()
    inv = corporate_api.invoices("Hotel Lisboa", fr=fr)
    assert len(inv) == 2                                     # no cross leak
    by_id = {i["invoice_id"]: i for i in inv}
    assert by_id["INV-1"]["status"] == "paid"
    assert by_id["INV-1"]["amount_minor"] == 52000
    assert by_id["INV-2"]["status"] == "open"
    assert all(i["currency"] == "EUR" for i in inv)          # never blended
