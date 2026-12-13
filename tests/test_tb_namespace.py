"""LIVERY_TB_NAMESPACE: sharing one TigerBeetle cluster with other apps.

The fake client here is shaped like the real 0.16 Python client: results
and accounts are objects (not dicts), result codes are enums whose str()
is a number, and lookups take plain ints.
"""

import enum
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "apps",
                                "livery_core"))

from livery_core.funds import tb_transport as T  # noqa: E402
from livery_core.funds.tigerbeetle import LedgerError  # noqa: E402


class Result(enum.IntEnum):
    EXISTS_WITH_DIFFERENT_LEDGER = 9
    EXISTS = 21


class RealShapedClient:
    def __init__(self):
        self.accounts = {}   # stored id -> SimpleNamespace
        self.transfers = {}
        self.foreign = {}    # ids owned by "another app": id -> ledger

    def create_accounts(self, batch):
        out = []
        for i, a in enumerate(batch):
            if a["id"] in self.foreign:
                code = (Result.EXISTS
                        if self.foreign[a["id"]] == a["ledger"]
                        else Result.EXISTS_WITH_DIFFERENT_LEDGER)
                out.append(SimpleNamespace(index=i, result=code))
            elif a["id"] in self.accounts:
                out.append(SimpleNamespace(index=i, result=Result.EXISTS))
            else:
                self.accounts[a["id"]] = SimpleNamespace(
                    id=a["id"], debits_posted=0, credits_posted=0)
        return out

    def create_transfers(self, batch):
        for t in batch:
            self.transfers[t["id"]] = t
            self.accounts[t["debit_account_id"]].debits_posted += t["amount"]
            self.accounts[t["credit_account_id"]].credits_posted += t["amount"]
        return []

    def lookup_accounts(self, ids):
        assert all(type(i) is int for i in ids), "real client takes ints"
        return [self.accounts[i] for i in ids if i in self.accounts]


def transport(namespace="", client=None):
    client = client or RealShapedClient()
    env = {"LIVERY_TB_ADDRESSES": "10.0.0.1:3000",
           "LIVERY_TB_NAMESPACE": namespace}
    return T.build_production_transport(
        env=env, client_factory=lambda a, c: client), client


def test_no_namespace_keeps_ids_unchanged():
    assert T._ns_id("", "account", 1001) == 1001
    tid = "6ba7b811-9dad-11d1-80b4-00c04fd430c8"
    assert T._ns_id("", "transfer", tid) == T._id128(tid)


def test_namespace_moves_ids_and_is_deterministic():
    a = T._ns_id("liveryos-dev", "account", 1001)
    assert a != 1001
    assert a == T._ns_id("liveryos-dev", "account", 1001)
    assert a != T._ns_id("liveryos-prod", "account", 1001)
    assert a != T._ns_id("liveryos-dev", "transfer", 1001)
    assert 0 < a < (1 << 128) - 1


def test_bootstrap_stores_namespaced_ids_and_is_rerunnable():
    tx, client = transport("liveryos-dev")
    assert T.bootstrap_platform_accounts(tx) == {"accounts": 8}
    assert 1001 not in client.accounts
    assert T._ns_id("liveryos-dev", "account", 1001) in client.accounts
    # Second run: the real client's EXISTS (str() == "21") is a no-op.
    assert T.bootstrap_platform_accounts(tx) == {"accounts": 8}


def test_lookup_maps_ids_back():
    tx, client = transport("liveryos-dev")
    T.bootstrap_platform_accounts(tx)
    out = tx({"operation": "lookup_accounts", "accounts": [1001, 2001]})
    assert sorted(a["account_id"] for a in out["accounts"]) == [1001, 2001]


def test_clash_with_another_apps_account_is_an_error():
    client = RealShapedClient()
    client.foreign[1001] = 7   # another app owns 1001 on another ledger
    tx, _ = transport("", client)
    with pytest.raises(LedgerError, match="EXISTS_WITH_DIFFERENT_LEDGER"):
        T.bootstrap_platform_accounts(tx)


def test_namespace_avoids_that_clash():
    client = RealShapedClient()
    client.foreign[1001] = 7
    tx, _ = transport("liveryos-dev", client)
    assert T.bootstrap_platform_accounts(tx) == {"accounts": 8}


def test_resolve_addresses_turns_names_into_ips():
    import socket

    def fake(host, port, family, kind):
        assert family == socket.AF_INET
        return [(family, kind, 6, "", ({"tb-0.svc": "10.0.0.6",
                                        "tb-1.svc": "10.0.0.7"}[host], port))]

    assert T.resolve_addresses(["tb-0.svc:3000", "10.1.2.3:3001",
                                "tb-1.svc:3000"], resolver=fake) == [
        "10.0.0.6:3000", "10.1.2.3:3001", "10.0.0.7:3000"]


def test_unresolvable_replica_is_a_config_error():
    def fail(*a):
        raise OSError("no such host")

    with pytest.raises(T.TransportConfigError, match="cannot resolve"):
        T.resolve_addresses(["nowhere.invalid:3000"], resolver=fail)
