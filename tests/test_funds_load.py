"""Funds load / concurrency tests — deterministic in-process benchmarks.

These tests exercise the saga, idempotency, instant-payout, and outbox
paths under ThreadPoolExecutor concurrency.  They are NOT production TPS
benchmarks (no network, no database, single-process GIL); they prove
correctness under contention and report honest throughput numbers.
"""
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_frappe  # noqa: E402
from livery_core.adapters.frappe_outbox import emit  # noqa: E402
from livery_core.adapters.events import Event  # noqa: E402
from livery_core.api import instant_payout_api  # noqa: E402
from livery_core.funds import (  # noqa: E402
    IdempotencyGuard,
    LedgerAdapter,
    PaymentSaga,
    SagaContext,
    SagaState,
    linked_transfers,
)
from livery_core.funds.idempotency import InMemoryIdemStore  # noqa: E402


# ---------------- helpers ----------------

def _psp_ok():
    return {
        "authorize": lambda b, a, c: {"authorized": True},
        "confirm_settlement": lambda b: {"settled": True},
        "payout": lambda t, a, c: {"paid": True},
        "void": lambda b: {"voided": True},
    }


def _make_ride(fr, name, driver_id="drv-1", currency="EUR",
               status="COMPLETED", settlement_status="SETTLED",
               earning=10000):
    doc = fr.get_doc({
        "doctype": "Livery Ride",
        "name": name,
        "driver_id": driver_id,
        "currency": currency,
        "status": "QUOTED",
        "settlement_status": "",
        "driver_earning_minor": 0,
    })
    doc.insert(ignore_permissions=True)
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


# ---------------- idempotency under contention ----------------

def test_200_concurrent_capture_exactly_once():
    """200 threads race to capture the SAME intent.
    Exactly one thread must win; the rest replay or conflict."""
    store = InMemoryIdemStore()
    guard = IdempotencyGuard(store, ttl_s=300)
    posted = []
    ledger = LedgerAdapter(lambda req: {"errors": []})
    ctx = SagaContext(saga_id="saga-load-1", booking_id="bk-load-1",
                      tenant="acme", currency="EUR",
                      fare_minor=1000, commission_minor=100)

    capture_count = [0]
    capture_lock = __import__("threading").Lock()

    def _capture():
        claim = guard.claim("capture-load-1")
        if not claim.acquired:
            if claim.state == "completed":
                return "replay"
            return "conflict"
        try:
            saga = PaymentSaga(ctx, ledger=ledger, psp=_psp_ok())
            saga.authorize()
            saga.capture()
            with capture_lock:
                capture_count[0] += 1
            guard.complete("capture-load-1", {"state": SagaState.CAPTURED})
            return "ok"
        except Exception:
            guard.fail("capture-load-1")
            raise

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=50) as pool:
        results = list(pool.map(lambda _: _capture(), range(200)))
    elapsed = time.perf_counter() - t0

    assert capture_count[0] == 1, f"expected exactly 1 capture, got {capture_count[0]}"
    assert results.count("ok") == 1
    assert results.count("replay") == 199
    throughput = 200 / elapsed
    print(f"[in-process benchmark] 200 concurrent captures: "
          f"{throughput:.1f} ops/sec (elapsed {elapsed:.3f}s)")


# ---------------- instant payout under contention ----------------

def test_500_parallel_payouts_no_double_pay():
    """500 concurrent instant-payout requests across 50 drivers × EUR/NGN.
    No driver may be double-paid; totals must be penny-exact per currency;
    no negative balances may appear."""
    fr = fake_frappe.make_frappe()

    # seed 50 drivers × 2 currencies with one settled ride each
    drivers = [f"drv-{i:02d}" for i in range(50)]
    currencies = ["EUR", "NGN"]
    for d in drivers:
        for c in currencies:
            _make_ride(fr, f"R-{d}-{c}", driver_id=d, currency=c, earning=20000)

    # each driver requests 5000 minor from each currency
    tasks = []
    for d in drivers:
        for c in currencies:
            tasks.append((d, c))

    # 5 requests per driver-currency pair = 500 total
    all_tasks = tasks * 5

    results_lock = __import__("threading").Lock()
    paid_counts = {}
    rejected_counts = {}
    total_paid = {"EUR": 0, "NGN": 0}

    def _request(task):
        d, c = task
        try:
            r = instant_payout_api.request(
                "lisboa_prime", d, c, 5000,
                fee_flat_minor=0, fee_pct_bps=0,
                per_day_cap_minor=50000,
                per_amount_cap_minor=20000,
                min_balance_minor=0, fr=fr)
            if r.get("created"):
                # process immediately
                res = instant_payout_api.process(
                    r["payout_id"], fr=fr,
                    psp_payout_fn=lambda driver, amt, cur: {
                        "paid": True, "reference": f"tx-{d}-{c}"})
                with results_lock:
                    if res["status"] == "PAID":
                        paid_counts[(d, c)] = paid_counts.get((d, c), 0) + 1
                        total_paid[c] += 5000
                    else:
                        rejected_counts[(d, c)] = rejected_counts.get((d, c), 0) + 1
            else:
                with results_lock:
                    rejected_counts[(d, c)] = rejected_counts.get((d, c), 0) + 1
        except Exception as e:
            with results_lock:
                rejected_counts[(d, c)] = rejected_counts.get((d, c), 0) + 1

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=64) as pool:
        pool.map(_request, all_tasks)
    elapsed = time.perf_counter() - t0

    # exactly one paid per driver-currency pair
    for d in drivers:
        for c in currencies:
            assert paid_counts.get((d, c), 0) == 1, \
                f"driver {d} {c}: expected 1 paid, got {paid_counts.get((d, c), 0)}"

    # penny-exact totals: 50 drivers × 5000 = 250000 per currency
    assert total_paid["EUR"] == 250000
    assert total_paid["NGN"] == 250000

    # no negative balances: each driver started with 20000, paid 5000
    for d in drivers:
        for c in currencies:
            el = instant_payout_api.my_eligible(d, c, fr=fr)
            assert el["eligible_minor"] >= 0, \
                f"negative balance for {d} {c}: {el['eligible_minor']}"
            assert el["eligible_minor"] == 15000

    throughput = 500 / elapsed
    print(f"[in-process benchmark] 500 parallel payouts: "
          f"{throughput:.1f} ops/sec (elapsed {elapsed:.3f}s)")


# ---------------- outbox emission under load ----------------

def test_outbox_load_no_lost_no_duplicate():
    """Concurrent outbox emits with deterministic event_ids.
    Duplicate inserts must fail safely; every unique event_id must be
    present exactly once."""
    fr = fake_frappe.make_frappe()
    event_ids = [f"evt-{i:04d}" for i in range(200)]

    emitted = []
    emit_lock = __import__("threading").Lock()

    def _emit(eid):
        ev = Event(
            event_id=eid,
            type="test.load",
            tenant="acme",
            payload={"seq": eid},
            occurred_at=datetime.now(timezone.utc),
        )
        try:
            emit(ev, fr=fr)
            with emit_lock:
                emitted.append(eid)
            return "ok"
        except fake_frappe.frappe.DuplicateEntryError:
            return "duplicate"
        except Exception as e:
            return f"error:{e}"

    # emit each event twice concurrently (400 calls for 200 events)
    tasks = event_ids * 2

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=50) as pool:
        results = list(pool.map(_emit, tasks))
    elapsed = time.perf_counter() - t0

    assert len(emitted) == 200, f"expected 200 unique events, got {len(emitted)}"
    assert len(set(emitted)) == 200
    assert results.count("ok") == 200
    assert results.count("duplicate") == 200

    # verify no lost events in store
    docs = fr.get_all("Livery Event Outbox", pluck="name")
    stored = set(docs)
    assert stored == set(event_ids)

    throughput = 400 / elapsed
    print(f"[in-process benchmark] 400 outbox emits (200 unique): "
          f"{throughput:.1f} ops/sec (elapsed {elapsed:.3f}s)")
