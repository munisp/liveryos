"""Production TigerBeetle transport — wires the funds layer to a real
TigerBeetle cluster.

The adapter in ``tigerbeetle.py`` is transport-injected: tests use an
in-memory transport, production uses the callable built here. If the
official TigerBeetle client is not installed or no address is
configured, this module raises ``NotWiredLedgerError`` — the funds
layer degrades HONESTLY and never pretends money moved.

Configuration (environment):
    LIVERY_TB_ADDRESSES   comma-separated replica addresses
                          (default "127.0.0.1:3000", matches compose)
    LIVERY_TB_CLUSTER_ID  TigerBeetle cluster id (default 0)

Money rules are unchanged at this boundary: integer minor units only,
one ledger per currency, deterministic ids (uuid5 -> UInt128) so a
retry regenerates the SAME transfer id and TigerBeetle deduplicates.
"""

from __future__ import annotations

import os
import uuid
from typing import Callable, Optional, Sequence

from .tigerbeetle import (ACCOUNTS, LEDGERS, LedgerError,
                          NotWiredLedgerError, Transport, account_id_for)

DEFAULT_ADDRESSES = "127.0.0.1:3000"
DEFAULT_CLUSTER_ID = 0

# Account class codes mirror the canonical chart in tigerbeetle.py.
_ACCOUNT_CODES = {
    "rider_payable": 100,        # liability
    "operator_receivable": 200,  # asset (receivable -> operator)
    "platform_revenue": 300,     # revenue
    "refund_reserve": 400,       # liability
}


class TransportConfigError(NotWiredLedgerError):
    pass


def tb_addresses(env: Optional[dict] = None) -> list:
    """Parse LIVERY_TB_ADDRESSES into a list of host:port strings."""
    source = env if env is not None else os.environ
    raw = source.get("LIVERY_TB_ADDRESSES", DEFAULT_ADDRESSES).strip()
    if not raw:
        raise TransportConfigError(
            "LIVERY_TB_ADDRESSES is empty — refusing to guess where the "
            "ledger lives")
    addresses = [a.strip() for a in raw.split(",") if a.strip()]
    if not addresses:
        raise TransportConfigError(
            "LIVERY_TB_ADDRESSES parsed to no addresses")
    return addresses


def tb_cluster_id(env: Optional[dict] = None) -> int:
    source = env if env is not None else os.environ
    raw = source.get("LIVERY_TB_CLUSTER_ID", str(DEFAULT_CLUSTER_ID))
    try:
        cid = int(raw)
    except ValueError as e:
        raise TransportConfigError(
            f"LIVERY_TB_CLUSTER_ID={raw!r} is not an integer") from e
    if cid < 0:
        raise TransportConfigError("cluster id must be non-negative")
    return cid


def _id128(transfer_id: str) -> int:
    """uuid5 string -> 128-bit int (TigerBeetle id type). Deterministic,
    so retries still deduplicate server-side."""
    return uuid.UUID(transfer_id).int


def _load_client_factory():
    """Import the official TigerBeetle Python client, or fail honestly."""
    try:
        import tigerbeetle as tb  # type: ignore
    except ImportError as e:
        raise NotWiredLedgerError(
            "official 'tigerbeetle' Python client is not installed — "
            "refusing to pretend the ledger is reachable. Install the "
            "client (pip install tigerbeetle) or inject a test "
            "transport.") from e
    return tb


def build_production_transport(
        env: Optional[dict] = None,
        client_factory: Optional[Callable] = None) -> Transport:
    """Build the production Transport callable.

    client_factory(addresses, cluster_id) -> client with
    create_accounts/create_transfers/lookup_accounts — injectable for
    tests. Default factory uses the official client (ClientSync).
    """
    addresses = tb_addresses(env)
    cluster_id = tb_cluster_id(env)

    if client_factory is None:
        tb = _load_client_factory()

        def client_factory(addrs: Sequence[str], cid: int):  # noqa: F811
            return tb.ClientSync(cluster_id=cid,
                                 replica_addresses=list(addrs))

    client = client_factory(addresses, cluster_id)

    def transport(request: dict) -> dict:
        op = request.get("operation")
        if op == "create_transfers":
            return _create_transfers(client, request["transfers"])
        if op == "lookup_accounts":
            return _lookup_accounts(client, request["accounts"])
        if op == "create_accounts":
            return _create_accounts(client, request["accounts"])
        raise LedgerError(f"unknown ledger operation {op!r}")

    return transport


def _create_transfers(client, transfers: list) -> dict:
    try:
        import tigerbeetle as tb  # type: ignore
        mk = tb.Transfer
    except ImportError:
        mk = None
    batch = []
    for t in transfers:
        fields = dict(
            id=_id128(t["id"]),
            debit_account_id=int(t["debit_account_id"]),
            credit_account_id=int(t["credit_account_id"]),
            amount=int(t["amount"]),
            ledger=int(t["ledger"]),
            code=int(t["code"]),
        )
        if mk is not None:
            tr = mk(**fields)
            if t.get("linked"):
                tr.flags = tr.flags | tb.TransferFlags.LINKED
            batch.append(tr)
        else:
            # Duck-typed client (tests): pass plain dicts, flags inline.
            fields["linked"] = bool(t.get("linked"))
            batch.append(fields)
    results = client.create_transfers(batch) or []
    # TigerBeetle returns one error entry per FAILED transfer; an empty
    # list means the whole chain posted (linked chains fail atomically).
    errors = [{"index": getattr(r, "index", i),
               "result": str(getattr(r, "result", r))}
              for i, r in enumerate(results)]
    return {"errors": errors}


def _lookup_accounts(client, account_ids: list) -> dict:
    try:
        import tigerbeetle as tb  # type: ignore
        mk = lambda i: tb.UInt128(i)  # noqa: E731
    except ImportError:
        mk = int
    found = client.lookup_accounts([mk(int(a)) for a in account_ids]) or []
    accounts = [{
        "account_id": int(getattr(a, "id", a.get("id"))),
        "debits_posted": int(getattr(a, "debits_posted",
                                     a.get("debits_posted", 0))),
        "credits_posted": int(getattr(a, "credits_posted",
                                      a.get("credits_posted", 0))),
    } for a in found]
    return {"accounts": accounts}


def _create_accounts(client, accounts: list) -> dict:
    try:
        import tigerbeetle as tb  # type: ignore
        mk = None
        cls = tb.Account
    except ImportError:
        mk = "dict"
        cls = None
    batch = []
    for a in accounts:
        fields = dict(
            id=int(a["account_id"]),
            ledger=int(a["ledger"]),
            code=int(a["code"]),
        )
        if cls is not None:
            batch.append(cls(**fields))
        else:
            batch.append(fields)
    results = client.create_accounts(batch) or []
    errors = [{"index": getattr(r, "index", i),
               "result": str(getattr(r, "result", r))}
              for i, r in enumerate(results)]
    return {"errors": errors}


def bootstrap_platform_accounts(transport: Transport) -> dict:
    """Idempotently create the four canonical platform accounts on the
    cluster. Exists-already results are NOT errors — re-running
    bootstrap must be a no-op, like every other money operation."""
    request = {"operation": "create_accounts",
               "accounts": [{
                   "account_id": account_id_for(account_id, currency),
                   "ledger": ledger_id,
                   "code": _ACCOUNT_CODES[name],
               } for name, account_id in ACCOUNTS.items()
               for currency, ledger_id in LEDGERS.items()]}
    response = transport(request)
    errors = [e for e in (response.get("errors") or [])
              if "exists" not in e["result"].lower()]
    if errors:
        raise LedgerError(f"account bootstrap failed: {errors}")
    return {"accounts": len(ACCOUNTS) * len(LEDGERS)}
