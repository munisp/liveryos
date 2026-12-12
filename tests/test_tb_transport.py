"""Production TigerBeetle transport tests.

CI has neither the official tigerbeetle client nor a running cluster —
that is the point: every test here proves the money boundary degrades
HONESTLY (NotWiredLedgerError, never fake success) or works against a
duck-typed injected client factory.
"""
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.funds import (  # noqa: E402
    LedgerAdapter, LedgerError, NotWiredLedgerError, PaymentSaga,
    SagaContext, SagaState, TransportConfigError, account_id_for,
    bootstrap_platform_accounts, build_production_transport,
    linked_transfers, tb_addresses, tb_cluster_id, transfer_id_for,
)
from livery_core.funds.tigerbeetle import ACCOUNTS, LEDGERS  # noqa: E402


# ---------------- config parsing ----------------

def test_addresses_default_and_parse():
    assert tb_addresses({}) == ["127.0.0.1:3000"]
    assert tb_addresses({"LIVERY_TB_ADDRESSES": "tb1:3000, tb2:3000"}) == \
        ["tb1:3000", "tb2:3000"]


def test_addresses_empty_refuses():
    with pytest.raises(TransportConfigError):
        tb_addresses({"LIVERY_TB_ADDRESSES": "  "})


def test_cluster_id_parse_and_validation():
    assert tb_cluster_id({}) == 0
    assert tb_cluster_id({"LIVERY_TB_CLUSTER_ID": "7"}) == 7
    with pytest.raises(TransportConfigError):
        tb_cluster_id({"LIVERY_TB_CLUSTER_ID": "abc"})
    with pytest.raises(TransportConfigError):
        tb_cluster_id({"LIVERY_TB_CLUSTER_ID": "-1"})


# ---------------- honest degrade ----------------

def test_missing_client_fails_closed():
    """Without the official client installed, the production transport
    refuses to pretend the ledger is reachable."""
    if any(m == "tigerbeetle" for m in sys.modules):
        pytest.skip("client present in this environment")
    try:
        import tigerbeetle  # noqa: F401
        pytest.skip("official client installed in this environment")
    except ImportError:
        pass
    with pytest.raises(NotWiredLedgerError, match="refusing to pretend"):
        build_production_transport({"LIVERY_TB_ADDRESSES": "tb:3000"})


# ---------------- duck-typed client ----------------

class FakeResult:
    def __init__(self, index, result):
        self.index = index
        self.result = result


class FakeClient:
    """Duck-typed TigerBeetle client: records calls, dedups transfers by
    id (like the real server), enforces linked-chain atomicity."""

    def __init__(self):
        self.transfers = {}       # id -> transfer
        self.accounts = {}        # id -> dict
        self.fail_next = False

    def create_accounts(self, batch):
        errors = []
        for i, a in enumerate(batch):
            aid = int(a["id"])
            if aid in self.accounts:
                errors.append(FakeResult(i, "exists"))
            else:
                self.accounts[aid] = dict(a, debits_posted=0,
                                          credits_posted=0)
        return errors

    def create_transfers(self, batch):
        if self.fail_next:
            # Atomic chain failure: NOTHING posts.
            return [FakeResult(0, "linked_event_failed")]
        errors = []
        for i, t in enumerate(batch):
            tid = int(t["id"]) if not isinstance(t["id"], str) \
                else uuid.UUID(t["id"]).int
            if tid in self.transfers:
                errors.append(FakeResult(i, "exists"))
                continue
            self.transfers[tid] = t
            dr = self.accounts[int(t["debit_account_id"])]
            cr = self.accounts[int(t["credit_account_id"])]
            dr["debits_posted"] += int(t["amount"])
            cr["credits_posted"] += int(t["amount"])
        return errors

    def lookup_accounts(self, ids):
        out = []
        for aid in ids:
            a = self.accounts.get(int(aid))
            if a:
                out.append(dict(a))
        return out


def fake_factory(store):
    def factory(addresses, cluster_id):
        assert addresses and cluster_id >= 0
        return store
    return factory


def make_wired():
    client = FakeClient()
    transport = build_production_transport(
        {"LIVERY_TB_ADDRESSES": "tb:3000"},
        client_factory=fake_factory(client))
    bootstrap_platform_accounts(transport)
    return client, transport


# ---------------- end-to-end over production wiring ----------------

def test_account_ids_namespaced_per_ledger():
    # EUR keeps base ids (backwards compatible); NGN lives in its own range.
    assert account_id_for(ACCOUNTS["rider_payable"], "EUR") == 1001
    assert account_id_for(ACCOUNTS["rider_payable"], "NGN") == 11001
    assert account_id_for(ACCOUNTS["platform_revenue"], "NGN") == 13001
    with pytest.raises(LedgerError, match="no ledger"):
        account_id_for(1001, "USD")
    with pytest.raises(LedgerError, match="out of range"):
        account_id_for(10000, "EUR")


def test_bootstrap_creates_all_accounts_both_ledgers():
    client, _ = make_wired()
    expected = len(ACCOUNTS) * len(LEDGERS)
    assert len(client.accounts) == expected
    # Every currency's account sits on its own ledger — never shared.
    eur = client.accounts[account_id_for(ACCOUNTS["rider_payable"], "EUR")]
    ngn = client.accounts[account_id_for(ACCOUNTS["rider_payable"], "NGN")]
    assert eur["ledger"] == LEDGERS["EUR"]
    assert ngn["ledger"] == LEDGERS["NGN"]


def test_bootstrap_idempotent():
    _, transport = make_wired()
    # Second run: exists-already is a no-op, not an error.
    assert bootstrap_platform_accounts(transport)["accounts"] == \
        len(ACCOUNTS) * len(LEDGERS)


def test_chain_posts_and_balances_move():
    client, transport = make_wired()
    adapter = LedgerAdapter(transport)
    acct = lambda n: account_id_for(ACCOUNTS[n], "EUR")  # noqa: E731
    chain = linked_transfers("saga-x", "capture",
                             ((acct("rider_payable"),
                               acct("operator_receivable"), 900),
                              (acct("rider_payable"),
                               acct("platform_revenue"), 100)), "EUR")
    assert adapter.post_chain(chain) == {"posted": 2}
    assert adapter.balance(acct("operator_receivable")) == 900
    assert adapter.balance(acct("platform_revenue")) == 100


def test_retry_is_exactly_once_by_deterministic_id():
    client, transport = make_wired()
    adapter = LedgerAdapter(transport)
    acct = lambda n: account_id_for(ACCOUNTS[n], "NGN")  # noqa: E731
    legs = ((acct("rider_payable"),
             acct("operator_receivable"), 5000),)
    chain1 = linked_transfers("saga-y", "capture", legs, "NGN")
    chain2 = linked_transfers("saga-y", "capture", legs, "NGN")
    assert transfer_id_for("saga-y", "capture", 0) == \
        transfer_id_for("saga-y", "capture", 0)
    adapter.post_chain(chain1)
    # Duplicate ids come back as errors from the server — the adapter
    # surfaces that honestly instead of double-posting.
    with pytest.raises(LedgerError, match="rejected chain"):
        adapter.post_chain(chain2)
    assert adapter.balance(acct("operator_receivable")) == 5000
    # And the EUR twin account is untouched — ledgers never mix.
    assert adapter.balance(
        account_id_for(ACCOUNTS["operator_receivable"], "EUR")) == 0


def test_atomic_failure_posts_nothing():
    client, transport = make_wired()
    adapter = LedgerAdapter(transport)
    client.fail_next = True
    acct = lambda n: account_id_for(ACCOUNTS[n], "EUR")  # noqa: E731
    chain = linked_transfers("saga-z", "capture",
                             ((acct("rider_payable"),
                               acct("operator_receivable"), 700),), "EUR")
    with pytest.raises(LedgerError):
        adapter.post_chain(chain)
    assert adapter.balance(acct("operator_receivable")) == 0


def test_wrong_ledger_account_id_refused():
    """An NGN transfer referencing an EUR-range account id is refused
    before it reaches the server — currency discipline by construction."""
    _, transport = make_wired()
    adapter = LedgerAdapter(transport)
    bad = linked_transfers("saga-bad", "capture",
                           ((account_id_for(ACCOUNTS["rider_payable"],
                                            "EUR"),
                             account_id_for(ACCOUNTS["operator_receivable"],
                                            "EUR"), 100),), "NGN")
    with pytest.raises(LedgerError, match="cross-ledger"):
        adapter.post_chain(bad)


def test_full_saga_over_production_transport():
    _, transport = make_wired()
    adapter = LedgerAdapter(transport)
    psp_calls = []
    psp = {
        "authorize": lambda b, amt, cur: psp_calls.append(
            ("authorize", amt, cur)) or {"authorized": True},
        "confirm_settlement": lambda b: {"settled": True},
        "payout": lambda tenant, amt, cur: psp_calls.append(
            ("payout", amt, cur)) or {"paid": True},
    }
    ctx = SagaContext(saga_id="saga-live", booking_id="BK-1",
                      tenant="lisboa", currency="EUR",
                      fare_minor=10000, commission_minor=2000)
    saga = PaymentSaga(ctx, ledger=adapter, psp=psp)
    assert saga.run() == SagaState.PAID_OUT
    assert adapter.balance(account_id_for(
        ACCOUNTS["operator_receivable"], "EUR")) == 8000
    assert adapter.balance(account_id_for(
        ACCOUNTS["platform_revenue"], "EUR")) == 2000
    assert ("payout", 8000, "EUR") in psp_calls


def test_full_saga_ngn_keeps_ledgers_separate():
    _, transport = make_wired()
    adapter = LedgerAdapter(transport)
    psp = {
        "authorize": lambda b, amt, cur: {"authorized": True},
        "confirm_settlement": lambda b: {"settled": True},
        "payout": lambda tenant, amt, cur: {"paid": True},
    }
    ctx = SagaContext(saga_id="saga-ngn", booking_id="BK-2",
                      tenant="lagos", currency="NGN",
                      fare_minor=100000, commission_minor=15000)
    assert PaymentSaga(ctx, ledger=adapter, psp=psp).run() == \
        SagaState.PAID_OUT
    assert adapter.balance(account_id_for(
        ACCOUNTS["operator_receivable"], "NGN")) == 85000
    # EUR twins stay at zero — the Lagos ride never touched them.
    assert adapter.balance(account_id_for(
        ACCOUNTS["operator_receivable"], "EUR")) == 0


def test_cross_currency_still_refused_at_adapter():
    _, transport = make_wired()
    adapter = LedgerAdapter(transport)
    eur = linked_transfers("s1", "capture",
                           ((account_id_for(ACCOUNTS["rider_payable"],
                                            "EUR"),
                             account_id_for(ACCOUNTS["operator_receivable"],
                                            "EUR"), 100),), "EUR")
    ngn = linked_transfers("s1", "capture",
                           ((account_id_for(ACCOUNTS["rider_payable"],
                                            "NGN"),
                             account_id_for(ACCOUNTS["operator_receivable"],
                                            "NGN"), 100),), "NGN")
    with pytest.raises(LedgerError, match="never blended"):
        adapter.post_chain(eur + ngn)
