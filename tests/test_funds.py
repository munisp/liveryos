"""Funds tests — ledger atomicity, saga compensation, reconciliation,
idempotency. The confidence-protection rules are validated, not asserted."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.funds import (  # noqa: E402
    Account, IdempotencyGuard, IdempotencyError, LedgerAdapter,
    LedgerError, NotWiredLedgerError, PaymentSaga, Reconciler,
    SagaContext, SagaError, SagaState, Statement, Transfer,
    linked_transfers, transfer_id_for,
)
from livery_core.funds.idempotency import InMemoryIdemStore  # noqa: E402


# ---------------- ledger ----------------

def mem_transport(posted=None):
    store = posted if posted is not None else []
    def t(req):
        if req["operation"] == "create_transfers":
            store.extend(req["transfers"])
            return {"errors": []}
        return {"accounts": [{"credits_posted": 500, "debits_posted": 200}]}
    return t


def test_transfer_refuses_float_and_cross_self():
    with pytest.raises(LedgerError, match="integer minor units"):
        Transfer("t", 1, 2, 19.99, "EUR", 10)
    with pytest.raises(LedgerError, match="differ"):
        Transfer("t", 1, 1, 100, "EUR", 10)
    with pytest.raises(LedgerError, match="positive"):
        Transfer("t", 1, 2, 0, "EUR", 10)


def test_unknown_currency_refused():
    with pytest.raises(LedgerError, match="no ledger"):
        Transfer("t", 1, 2, 100, "USD", 10)


def test_transfer_ids_deterministic_for_retry():
    a = transfer_id_for("saga-1", "capture", 0)
    b = transfer_id_for("saga-1", "capture", 0)
    assert a == b                                  # exactly-once by id
    assert a != transfer_id_for("saga-1", "capture", 1)


def test_linked_chain_marks_all_but_last():
    chain = linked_transfers("s1", "capture",
                             ((1001, 2001, 900), (1001, 3001, 100)), "EUR")
    assert chain[0].linked is True
    assert chain[1].linked is False


def test_adapter_fails_closed_without_transport():
    with pytest.raises(NotWiredLedgerError, match="refusing to pretend"):
        LedgerAdapter().post_chain(
            linked_transfers("s1", "capture", ((1001, 2001, 100),), "EUR"))


def test_adapter_refuses_cross_currency_chain():
    a = Transfer("t1", 1, 2, 100, "EUR", 10, linked=True)
    b = Transfer("t2", 3, 4, 100, "NGN", 11)
    with pytest.raises(LedgerError, match="never blended"):
        LedgerAdapter(mem_transport()).post_chain((a, b))


def test_ledger_rejection_posts_nothing():
    def bad(req):
        return {"errors": [{"index": 0, "result": "exceeds_credits"}]}
    with pytest.raises(LedgerError, match="no leg posted"):
        LedgerAdapter(bad).post_chain(
            linked_transfers("s1", "capture", ((1001, 2001, 100),), "EUR"))


# ---------------- saga ----------------

def ctx(fare=1000, commission=100):
    return SagaContext(saga_id="saga-1", booking_id="bk-1", tenant="acme",
                       currency="EUR", fare_minor=fare,
                       commission_minor=commission)


def psp_ok():
    return {"authorize": lambda b, a, c: {"authorized": True},
            "confirm_settlement": lambda b: {"settled": True},
            "payout": lambda t, a, c: {"paid": True},
            "void": lambda b: {"voided": True}}


def test_saga_happy_path_full_run():
    posted = []
    s = PaymentSaga(ctx(), ledger=LedgerAdapter(mem_transport(posted)),
                    psp=psp_ok())
    assert s.run() == SagaState.PAID_OUT
    assert s.completed == ["authorize", "capture", "settle", "payout"]
    # capture chain: operator leg 900 + platform leg 100 = fare 1000
    amounts = sorted(t["amount"] for t in posted)
    assert amounts == [100, 900]


def test_saga_steps_enforce_order():
    s = PaymentSaga(ctx(), ledger=LedgerAdapter(mem_transport()), psp=psp_ok())
    with pytest.raises(SagaError, match="out of order"):
        s.capture()                                # before authorize


def test_saga_declined_authorization_moves_nothing():
    posted = []
    psp = dict(psp_ok())
    psp["authorize"] = lambda b, a, c: {"authorized": False,
                                        "reason": "insufficient funds"}
    s = PaymentSaga(ctx(), ledger=LedgerAdapter(mem_transport(posted)),
                    psp=psp)
    with pytest.raises(SagaError, match="declined"):
        s.run()
    assert posted == []                            # no money moved


def test_saga_settle_failure_keeps_money_captured_never_pays_out():
    psp = dict(psp_ok())
    psp["confirm_settlement"] = lambda b: {"settled": False}
    s = PaymentSaga(ctx(), ledger=LedgerAdapter(mem_transport()), psp=psp)
    with pytest.raises(SagaError):
        s.run()
    assert s.state in (SagaState.COMPENSATED, SagaState.FAILED)
    assert "payout" not in s.completed


def test_saga_capture_failure_compensates_authorization():
    voided = []
    psp = dict(psp_ok())
    psp["void"] = lambda b: voided.append(b)
    def failing_ledger(req):
        return {"errors": [{"index": 0, "result": "closed"}]}
    s = PaymentSaga(ctx(), ledger=LedgerAdapter(failing_ledger), psp=psp)
    with pytest.raises(LedgerError, match="no leg posted"):
        s.run()
    assert voided == ["bk-1"]                      # rider never charged


def test_saga_payout_failure_reverses_capture_chain():
    posted = []
    psp = dict(psp_ok())
    psp["payout"] = lambda t, a, c: {"paid": False, "reason": "bank down"}
    s = PaymentSaga(ctx(), ledger=LedgerAdapter(mem_transport(posted)),
                    psp=psp)
    with pytest.raises(SagaError, match="bank down"):
        s.run()
    # capture chain (900+100) then reverse chain (900+100): rider whole
    debits = sorted((t["debit_account_id"], t["amount"]) for t in posted)
    assert (2001, 900) in debits                   # operator leg reversed
    assert (3001, 100) in debits                   # platform leg reversed
    assert s.state == SagaState.COMPENSATED


def test_saga_compensation_error_goes_failed_not_silent():
    psp = dict(psp_ok())
    psp["payout"] = lambda t, a, c: {"paid": False, "reason": "x"}
    psp["void"] = lambda b: (_ for _ in ()).throw(RuntimeError("psp down"))
    s = PaymentSaga(ctx(), ledger=LedgerAdapter(mem_transport()), psp=psp)
    with pytest.raises(SagaError):
        s.run()
    assert s.state == SagaState.FAILED             # page a human
    assert s.compensation_errors


def test_saga_commission_cannot_exceed_fare():
    with pytest.raises(SagaError, match="negative ride"):
        ctx(fare=100, commission=200)


# ---------------- reconciliation ----------------

def test_reconciliation_matched_batch_balances():
    r = Reconciler()
    rep = r.reconcile(
        ledger_entries={"bk-1": (1000, "EUR")},
        statements=(Statement("bk-1", 1000, "EUR", "capture"),))
    assert rep.balanced and rep.matched == 1


def test_reconciliation_reports_never_corrects():
    r = Reconciler()
    rep = r.reconcile(
        ledger_entries={"bk-1": (1000, "EUR"), "bk-3": (500, "EUR")},
        statements=(Statement("bk-1", 999, "EUR", "capture"),
                    Statement("bk-2", 700, "EUR", "capture")))
    kinds = sorted(d.kind for d in rep.discrepancies)
    assert kinds == ["amount_mismatch", "missing_in_ledger",
                     "missing_in_psp"]
    assert not rep.balanced


def test_reconciliation_flags_currency_mismatch():
    rep = Reconciler().reconcile(
        ledger_entries={"bk-1": (1000, "EUR")},
        statements=(Statement("bk-1", 1000, "NGN", "capture"),))
    assert rep.discrepancies[0].kind == "currency_mismatch"


def test_statement_refuses_float():
    with pytest.raises(Exception, match="integer minor units"):
        Statement("r", 10.5, "EUR", "capture")


# ---------------- idempotency ----------------

def test_idempotency_completed_replays_result():
    g = IdempotencyGuard(InMemoryIdemStore())
    c1 = g.claim("cmd-1")
    assert c1.acquired
    g.complete("cmd-1", {"transfer": "t-1"})
    c2 = g.claim("cmd-1")
    assert not c2.acquired and c2.state == "completed"
    assert c2.result == {"transfer": "t-1"}        # replay, not re-charge


def test_idempotency_in_flight_conflicts_not_double_charge():
    g = IdempotencyGuard(InMemoryIdemStore())
    c1 = g.claim("cmd-1")
    c2 = g.claim("cmd-1")
    assert c1.acquired and not c2.acquired
    assert c2.state == "processing"


def test_idempotency_failed_allows_retry():
    clock = [1000.0]
    g = IdempotencyGuard(InMemoryIdemStore(clock=lambda: clock[0]),
                         ttl_s=60)
    g.claim("cmd-1")
    g.fail("cmd-1")
    assert g.claim("cmd-1").acquired               # explicit failure retried


def test_idempotency_key_expires():
    clock = [1000.0]
    g = IdempotencyGuard(InMemoryIdemStore(clock=lambda: clock[0]),
                         ttl_s=60)
    g.claim("cmd-1")
    clock[0] += 120
    assert g.claim("cmd-1").acquired               # TTL passed: new attempt


def test_idempotency_requires_key_and_positive_ttl():
    with pytest.raises(IdempotencyError, match="positive"):
        IdempotencyGuard(InMemoryIdemStore(), ttl_s=0)
    g = IdempotencyGuard(InMemoryIdemStore())
    with pytest.raises(IdempotencyError, match="key required"):
        g.claim("")
