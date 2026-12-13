"""Instant payout tests — eligibility, double-pay prevention, fee math,
limits, compensation, batch reconciliation penny-exact."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_frappe  # noqa: E402
from livery_core.funds.instant_payouts import (  # noqa: E402
    FeeConfig,
    InstantPayout,
    InstantPayoutError,
    LimitConfig,
    assert_instant_transition,
    batch_adjustment_for_instant,
    check_limits,
    compensate_failed,
    compute_eligible,
    process_instant_payout,
    request_instant_payout,
)
from livery_core.funds.payouts import EarningLine  # noqa: E402
from livery_core.api import instant_payout_api  # noqa: E402

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def _ride(driver_id="drv-1", currency="EUR", status="COMPLETED",
          settlement_status="SETTLED", earning=5000):
    return {
        "driver_id": driver_id,
        "currency": currency,
        "status": status,
        "settlement_status": settlement_status,
        "driver_earning_minor": earning,
    }


def _line(driver_id="drv-1", currency="EUR", amount=5000, kind="earning"):
    return EarningLine(
        ride_id="R-1", driver_id=driver_id, amount_minor=amount,
        currency=currency, earned_at=NOW, kind=kind)


# ---------------- domain rules ----------------

def test_compute_eligible_completed_settled_only():
    rides = [
        _ride(status="COMPLETED", settlement_status="SETTLED", earning=5000),
        _ride(status="COMPLETED", settlement_status="PENDING", earning=3000),
        _ride(status="CANCELLED", settlement_status="SETTLED", earning=2000),
    ]
    assert compute_eligible("drv-1", "EUR", rides=rides,
                            already_batched_lines=[], prior_instant_payouts=[]) == 5000


def test_compute_eligible_subtracts_batched():
    rides = [_ride(earning=10000)]
    batched = [_line(amount=3000)]
    assert compute_eligible("drv-1", "EUR", rides=rides,
                            already_batched_lines=batched,
                            prior_instant_payouts=[]) == 7000


def test_compute_eligible_subtracts_prior_instant_payouts():
    rides = [_ride(earning=20000)]
    from livery_core.funds.instant_payouts import InstantPayout
    prior = [
        InstantPayout("ip-1", "t", "drv-1", "EUR", 5000, 50, 4950,
                      status="PAID", requested_at=NOW),
        InstantPayout("ip-2", "t", "drv-1", "EUR", 2000, 20, 1980,
                      status="FAILED", requested_at=NOW),
    ]
    assert compute_eligible("drv-1", "EUR", rides=rides,
                            already_batched_lines=[],
                            prior_instant_payouts=prior) == 15000


def test_compute_eligible_never_negative():
    rides = [_ride(earning=100)]
    batched = [_line(amount=5000)]
    assert compute_eligible("drv-1", "EUR", rides=rides,
                            already_batched_lines=batched,
                            prior_instant_payouts=[]) == 0


def test_fee_flat_only():
    cfg = FeeConfig("EUR", flat_minor=100, pct_bps=0)
    assert cfg.compute(10000) == 100


def test_fee_pct_only():
    cfg = FeeConfig("EUR", flat_minor=0, pct_bps=150)  # 1.5%
    assert cfg.compute(10000) == 150


def test_fee_flat_plus_pct():
    cfg = FeeConfig("EUR", flat_minor=50, pct_bps=100)  # 1%
    assert cfg.compute(10000) == 150


def test_fee_zero_for_zero_amount():
    cfg = FeeConfig("EUR", flat_minor=50, pct_bps=100)
    assert cfg.compute(0) == 0


def test_limits_per_amount_cap():
    cfg = LimitConfig("EUR", per_day_cap_minor=50000,
                      per_amount_cap_minor=10000, min_balance_minor=500)
    reason = check_limits(15000, 14500, "EUR",
                          driver_id="drv-1", limit_config=cfg,
                          prior_instant_payouts=[], now=NOW)
    assert reason and "per-amount cap" in reason


def test_limits_min_balance():
    cfg = LimitConfig("EUR", per_day_cap_minor=50000,
                      per_amount_cap_minor=20000, min_balance_minor=1000)
    reason = check_limits(500, 400, "EUR",
                          driver_id="drv-1", limit_config=cfg,
                          prior_instant_payouts=[], now=NOW)
    assert reason and "minimum balance" in reason


def test_limits_daily_cap():
    cfg = LimitConfig("EUR", per_day_cap_minor=10000,
                      per_amount_cap_minor=5000, min_balance_minor=0)
    prior = [
        request_instant_payout(
            tenant="t", driver_id="drv-1", currency="EUR",
            requested_gross_minor=7000,
            fee_config=FeeConfig("EUR"),
            limit_config=LimitConfig("EUR", per_day_cap_minor=10000,
                                     per_amount_cap_minor=20000,
                                     min_balance_minor=0),
            rides=[_ride(earning=20000)],
            already_batched_lines=[],
            prior_instant_payouts=[],
            now=NOW,
        ).transition("PROCESSING").transition("PAID"),
    ]
    reason = check_limits(4000, 4000, "EUR",
                          driver_id="drv-1", limit_config=cfg,
                          prior_instant_payouts=prior, now=NOW)
    assert reason and "daily cap" in reason


def test_limits_pass_when_within():
    cfg = LimitConfig("EUR", per_day_cap_minor=50000,
                      per_amount_cap_minor=20000, min_balance_minor=500)
    assert check_limits(10000, 9500, "EUR",
                        driver_id="drv-1", limit_config=cfg,
                        prior_instant_payouts=[], now=NOW) is None


def test_request_validates_eligibility():
    with pytest.raises(InstantPayoutError, match="exceeds eligible"):
        request_instant_payout(
            tenant="t", driver_id="drv-1", currency="EUR",
            requested_gross_minor=9999,
            fee_config=FeeConfig("EUR"),
            limit_config=LimitConfig("EUR", 50000, 20000, 0),
            rides=[_ride(earning=100)],
            already_batched_lines=[],
            prior_instant_payouts=[])


def test_request_rejects_negative_net():
    with pytest.raises(InstantPayoutError, match="exceeds gross"):
        request_instant_payout(
            tenant="t", driver_id="drv-1", currency="EUR",
            requested_gross_minor=100,
            fee_config=FeeConfig("EUR", flat_minor=200),
            limit_config=LimitConfig("EUR", 50000, 20000, 0),
            rides=[_ride(earning=1000)],
            already_batched_lines=[],
            prior_instant_payouts=[])


def test_request_sets_idempotency_key():
    ip = request_instant_payout(
        tenant="t", driver_id="drv-1", currency="EUR",
        requested_gross_minor=5000,
        fee_config=FeeConfig("EUR"),
        limit_config=LimitConfig("EUR", 50000, 20000, 0),
        rides=[_ride(earning=10000)],
        already_batched_lines=[],
        prior_instant_payouts=[])
    assert ip.idempotency_key.startswith("ip_")
    assert ip.settlement_key.startswith("ip_")


def test_process_happy_path():
    ip = request_instant_payout(
        tenant="t", driver_id="drv-1", currency="EUR",
        requested_gross_minor=5000,
        fee_config=FeeConfig("EUR"),
        limit_config=LimitConfig("EUR", 50000, 20000, 0),
        rides=[_ride(earning=10000)],
        already_batched_lines=[],
        prior_instant_payouts=[])
    processed = process_instant_payout(
        ip, psp_payout_fn=lambda d, a, c: {"paid": True, "reference": "tx-1"})
    assert processed.status == "PAID"
    assert processed.provenance["psp_reference"] == "tx-1"


def test_process_fraud_hold_becomes_rejected():
    ip = request_instant_payout(
        tenant="t", driver_id="drv-1", currency="EUR",
        requested_gross_minor=5000,
        fee_config=FeeConfig("EUR"),
        limit_config=LimitConfig("EUR", 50000, 20000, 0),
        rides=[_ride(earning=10000)],
        already_batched_lines=[],
        prior_instant_payouts=[])
    processed = process_instant_payout(
        ip,
        psp_payout_fn=lambda d, a, c: {"paid": True, "reference": "tx-1"},
        fraud_check_fn=lambda ctx: {"action": "hold", "score": 0.95})
    assert processed.status == "REJECTED"
    assert processed.provenance["fraud"]["action"] == "hold"


def test_process_fraud_flag_does_not_block():
    ip = request_instant_payout(
        tenant="t", driver_id="drv-1", currency="EUR",
        requested_gross_minor=5000,
        fee_config=FeeConfig("EUR"),
        limit_config=LimitConfig("EUR", 50000, 20000, 0),
        rides=[_ride(earning=10000)],
        already_batched_lines=[],
        prior_instant_payouts=[])
    processed = process_instant_payout(
        ip,
        psp_payout_fn=lambda d, a, c: {"paid": True, "reference": "tx-1"},
        fraud_check_fn=lambda ctx: {"action": "flag", "score": 0.75})
    assert processed.status == "PAID"
    assert processed.provenance["fraud"]["action"] == "flag"


def test_process_psp_failure_compensates():
    ip = request_instant_payout(
        tenant="t", driver_id="drv-1", currency="EUR",
        requested_gross_minor=5000,
        fee_config=FeeConfig("EUR"),
        limit_config=LimitConfig("EUR", 50000, 20000, 0),
        rides=[_ride(earning=10000)],
        already_batched_lines=[],
        prior_instant_payouts=[])
    processed = process_instant_payout(
        ip, psp_payout_fn=lambda d, a, c: {"paid": False, "reason": "bank down"})
    assert processed.status == "FAILED"
    compensated = compensate_failed(processed)
    assert compensated.provenance["compensated"]


def test_batch_adjustment_negative_exact():
    ip = request_instant_payout(
        tenant="t", driver_id="drv-1", currency="EUR",
        requested_gross_minor=7500,
        fee_config=FeeConfig("EUR", flat_minor=50),
        limit_config=LimitConfig("EUR", 50000, 20000, 0),
        rides=[_ride(earning=10000)],
        already_batched_lines=[],
        prior_instant_payouts=[])
    adj = batch_adjustment_for_instant(ip)
    assert adj.amount_minor == -7500
    assert adj.currency == "EUR"
    assert adj.kind == "adjustment"


def test_transition_graph():
    assert_instant_transition("REQUESTED", "PROCESSING")
    assert_instant_transition("PROCESSING", "PAID")
    assert_instant_transition("PROCESSING", "FAILED")
    assert_instant_transition("PROCESSING", "REJECTED")
    with pytest.raises(InstantPayoutError, match="illegal"):
        assert_instant_transition("PAID", "FAILED")
    with pytest.raises(InstantPayoutError, match="illegal"):
        assert_instant_transition("REQUESTED", "PAID")


# ---------------- API / fake_frappe integration ----------------

def _fr():
    return fake_frappe.make_frappe()


def _make_ride(fr, name, driver_id="drv-1", currency="EUR",
               status="COMPLETED", settlement_status="SETTLED",
               earning=10000):
    # Livery Ride is born QUOTED; walk LEGAL_TRANSITIONS hops
    doc = fr.get_doc({
        "doctype": "Livery Ride",
        "name": name,
        "driver": driver_id,
        "currency": currency,
        "status": "QUOTED",
        "settlement_status": "",
        "driver_earning_minor": 0,
    })
    doc.insert(ignore_permissions=True)
    # walk to target status
    path = ["ASSIGNED", "EN_ROUTE", "AT_PICKUP", "IN_PROGRESS", "COMPLETED"]
    for st in path:
        if st == status:
            break
        doc.status = st
        doc.save(ignore_permissions=True)
    doc.status = status
    doc.settlement_status = settlement_status
    doc.driver_earning_minor = earning
    doc.save(ignore_permissions=True)


def test_api_request_and_status():
    fr = _fr()
    _make_ride(fr, "R-1", earning=20000)
    r = instant_payout_api.request(
        "lisboa_prime", "drv-1", "EUR", 5000,
        fee_flat_minor=0, fee_pct_bps=0,
        per_day_cap_minor=50000, per_amount_cap_minor=20000,
        min_balance_minor=0, fr=fr)
    assert r["ok"] and r["created"]
    pid = r["payout_id"]
    s = instant_payout_api.status(pid, fr=fr)
    assert s["ok"] and s["status"] == "REQUESTED"
    assert s["gross_minor"] == 5000


def test_api_request_idempotent():
    fr = _fr()
    _make_ride(fr, "R-1", earning=20000)
    r1 = instant_payout_api.request(
        "lisboa_prime", "drv-1", "EUR", 5000,
        fee_flat_minor=0, fee_pct_bps=0,
        per_day_cap_minor=50000, per_amount_cap_minor=20000,
        min_balance_minor=0, fr=fr)
    r2 = instant_payout_api.request(
        "lisboa_prime", "drv-1", "EUR", 5000,
        fee_flat_minor=0, fee_pct_bps=0,
        per_day_cap_minor=50000, per_amount_cap_minor=20000,
        min_balance_minor=0, fr=fr)
    assert r1["payout_id"] == r2["payout_id"]
    assert not r2["created"]


def test_api_process_paid():
    fr = _fr()
    _make_ride(fr, "R-1", earning=20000)
    r = instant_payout_api.request(
        "lisboa_prime", "drv-1", "EUR", 5000,
        fee_flat_minor=0, fee_pct_bps=0,
        per_day_cap_minor=50000, per_amount_cap_minor=20000,
        min_balance_minor=0, fr=fr)
    pid = r["payout_id"]
    res = instant_payout_api.process(
        pid, fr=fr,
        psp_payout_fn=lambda d, a, c: {"paid": True, "reference": "tx-1"})
    assert res["ok"] and res["status"] == "PAID"
    doc = fr.get_doc("Livery Instant Payout", pid)
    assert doc.status == "PAID"


def test_api_process_rejected_by_fraud():
    fr = _fr()
    _make_ride(fr, "R-1", earning=20000)
    r = instant_payout_api.request(
        "lisboa_prime", "drv-1", "EUR", 5000,
        fee_flat_minor=0, fee_pct_bps=0,
        per_day_cap_minor=50000, per_amount_cap_minor=20000,
        min_balance_minor=0, fr=fr)
    pid = r["payout_id"]
    res = instant_payout_api.process(
        pid, fr=fr,
        psp_payout_fn=lambda d, a, c: {"paid": True, "reference": "tx-1"},
        fraud_check_fn=lambda ctx: {"action": "hold"})
    assert res["status"] == "REJECTED"


def test_api_double_pay_impossible():
    """A paid instant payout reduces eligibility so the driver cannot
    request the same amount again."""
    fr = _fr()
    _make_ride(fr, "R-1", earning=10000)
    r1 = instant_payout_api.request(
        "lisboa_prime", "drv-1", "EUR", 5000,
        fee_flat_minor=0, fee_pct_bps=0,
        per_day_cap_minor=50000, per_amount_cap_minor=20000,
        min_balance_minor=0, fr=fr)
    instant_payout_api.process(
        r1["payout_id"], fr=fr,
        psp_payout_fn=lambda d, a, c: {"paid": True})
    r2 = instant_payout_api.request(
        "lisboa_prime", "drv-1", "EUR", 6000,
        fee_flat_minor=0, fee_pct_bps=0,
        per_day_cap_minor=50000, per_amount_cap_minor=20000,
        min_balance_minor=0, fr=fr)
    assert not r2["ok"]
    assert "exceeds eligible" in r2["reason"]


def test_api_batch_reconciliation_penny_exact():
    """An instant payout creates a negative adjustment line that, when
    included in the next batch, makes the batch total penny-exact."""
    fr = _fr()
    _make_ride(fr, "R-1", earning=10000)
    r = instant_payout_api.request(
        "lisboa_prime", "drv-1", "EUR", 5000,
        fee_flat_minor=0, fee_pct_bps=0,
        per_day_cap_minor=50000, per_amount_cap_minor=20000,
        min_balance_minor=0, fr=fr)
    pid = r["payout_id"]
    instant_payout_api.process(
        pid, fr=fr,
        psp_payout_fn=lambda d, a, c: {"paid": True})
    doc = fr.get_doc("Livery Instant Payout", pid)
    payout = instant_payout_api._from_doc(doc)
    adj = batch_adjustment_for_instant(payout)
    assert adj.amount_minor == -5000
    assert adj.currency == "EUR"
    assert adj.kind == "adjustment"
    # When the next batch includes this adjustment, total = ride earnings + adjustment
    # = 10000 + (-5000) = 5000, which is exactly the remaining accrual.


def test_api_my_eligible():
    fr = _fr()
    _make_ride(fr, "R-1", earning=15000)
    _make_ride(fr, "R-2", earning=5000)
    el = instant_payout_api.my_eligible("drv-1", "EUR", fr=fr)
    assert el["eligible_minor"] == 20000


def test_invoiced_ride_still_counts():
    # Billing the client must not take the earning away from the driver.
    rides = [
        _ride(status="INVOICED", settlement_status="SETTLED", earning=4000),
        _ride(status="INVOICED", settlement_status="PENDING", earning=9000),
        _ride(status="NO_SHOW", settlement_status="SETTLED", earning=7000),
    ]
    assert compute_eligible("drv-1", "EUR", rides=rides,
                            already_batched_lines=[], prior_instant_payouts=[]) == 4000


def test_waiting_request_holds_its_money():
    # A REQUESTED payout not yet processed must not be claimable again.
    waiting = InstantPayout(payout_id="ip-1", tenant="t", driver_id="drv-1",
                            currency="EUR", gross_minor=3000, fee_minor=0,
                            net_minor=3000, status="REQUESTED")
    rejected = InstantPayout(payout_id="ip-2", tenant="t", driver_id="drv-1",
                             currency="EUR", gross_minor=1000, fee_minor=0,
                             net_minor=1000, status="REJECTED")
    assert compute_eligible("drv-1", "EUR", rides=[_ride(earning=5000)],
                            already_batched_lines=[],
                            prior_instant_payouts=[waiting, rejected]) == 2000
