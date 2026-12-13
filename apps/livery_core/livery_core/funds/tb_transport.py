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
    LIVERY_TB_NAMESPACE   optional; mixed into every account and transfer
                          id so LiveryOS can share a TigerBeetle cluster
                          with other apps (empty = ids unchanged)

Money rules are unchanged at this boundary: integer minor units only,
one ledger per currency, deterministic ids (uuid5 -> UInt128) so a
retry regenerates the SAME transfer id and TigerBeetle deduplicates.
"""

from __future__ import annotations

import hashlib
import ipaddress
import os
import socket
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


def resolve_addresses(addresses: Sequence[str],
                      resolver: Callable = socket.getaddrinfo) -> list:
    """The TigerBeetle client accepts IP:port only (a hostname is
    ADDRESS_INVALID). Resolve hostnames, such as Kubernetes headless
    service names, to IPv4 at connect time; IPs pass through unchanged."""
    out = []
    for addr in addresses:
        host, sep, port = addr.rpartition(":")
        if not sep:
            host, port = addr, "3000"
        try:
            ipaddress.ip_address(host.strip("[]"))
            out.append(addr if sep else f"{host}:{port}")
            continue
        except ValueError:
            pass
        try:
            infos = resolver(host, int(port), socket.AF_INET,
                             socket.SOCK_STREAM)
        except (OSError, ValueError) as e:
            raise TransportConfigError(
                f"cannot resolve TigerBeetle replica {addr!r}: {e}") from e
        if not infos:
            raise TransportConfigError(
                f"cannot resolve TigerBeetle replica {addr!r}")
        out.append(f"{infos[0][4][0]}:{port}")
    return out


def tb_namespace(env: Optional[dict] = None) -> str:
    source = env if env is not None else os.environ
    return source.get("LIVERY_TB_NAMESPACE", "").strip()


_U128_MAX = (1 << 128) - 1


def _ns_id(namespace: str, kind: str, value) -> int:
    """Id as stored in TigerBeetle. Without a namespace: the id itself
    (accounts) or the uuid's 128 bits (transfers). With one: sha256 of
    "namespace:kind:value", first 16 bytes, so ids from different apps
    sharing one cluster never meet. 0 and 2^128-1 are reserved by
    TigerBeetle and never produced."""
    if not namespace:
        return _id128(value) if kind == "transfer" else int(value)
    digest = hashlib.sha256(f"{namespace}:{kind}:{value}".encode()).digest()
    n = int.from_bytes(digest[:16], "big")
    return n ^ 1 if n in (0, _U128_MAX) else n


def _result_name(r, i: int) -> dict:
    """One error entry with the result's NAME (e.g. "EXISTS",
    "EXISTS_WITH_DIFFERENT_LEDGER"); the real client's enums print as
    numbers, and only an exact EXISTS means "already done"."""
    result = getattr(r, "result", r)
    name = getattr(result, "name", None) or str(result)
    return {"index": getattr(r, "index", i), "result": name}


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
    namespace = tb_namespace(env)

    # Real client objects only for the real client; an injected factory
    # (tests) gets plain dicts, whether or not the package is installed.
    real = client_factory is None
    if client_factory is None:
        tb = _load_client_factory()

        def client_factory(addrs: Sequence[str], cid: int):  # noqa: F811
            # The real client takes one comma-separated string.
            return tb.ClientSync(
                cluster_id=cid,
                replica_addresses=",".join(resolve_addresses(addrs)))

    client = client_factory(addresses, cluster_id)

    def transport(request: dict) -> dict:
        op = request.get("operation")
        if op == "create_transfers":
            return _create_transfers(client, request["transfers"], namespace,
                                     real)
        if op == "lookup_accounts":
            return _lookup_accounts(client, request["accounts"], namespace)
        if op == "create_accounts":
            return _create_accounts(client, request["accounts"], namespace,
                                    real)
        raise LedgerError(f"unknown ledger operation {op!r}")

    return transport


def _create_transfers(client, transfers: list, namespace: str = "",
                      real: bool = False) -> dict:
    mk = None
    if real:
        import tigerbeetle as tb  # type: ignore
        mk = tb.Transfer
    batch = []
    for t in transfers:
        fields = dict(
            id=_ns_id(namespace, "transfer", t["id"]),
            debit_account_id=_ns_id(namespace, "account",
                                    int(t["debit_account_id"])),
            credit_account_id=_ns_id(namespace, "account",
                                     int(t["credit_account_id"])),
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
    errors = [_result_name(r, i) for i, r in enumerate(results)]
    return {"errors": errors}


def _field(obj, name: str, default=0):
    # Real client: dataclass attributes. Test doubles: dicts.
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _lookup_accounts(client, account_ids: list, namespace: str = "") -> dict:
    # The real client takes plain ints (there is no tb.UInt128). Results
    # are mapped back to the caller's account ids.
    stored = {_ns_id(namespace, "account", int(a)): int(a)
              for a in account_ids}
    found = client.lookup_accounts(list(stored)) or []
    accounts = [{
        "account_id": stored.get(int(_field(a, "id")), int(_field(a, "id"))),
        "debits_posted": int(_field(a, "debits_posted")),
        "credits_posted": int(_field(a, "credits_posted")),
    } for a in found]
    return {"accounts": accounts}


def _create_accounts(client, accounts: list, namespace: str = "",
                     real: bool = False) -> dict:
    cls = None
    if real:
        import tigerbeetle as tb  # type: ignore
        cls = tb.Account
    batch = []
    for a in accounts:
        fields = dict(
            id=_ns_id(namespace, "account", int(a["account_id"])),
            ledger=int(a["ledger"]),
            code=int(a["code"]),
        )
        if cls is not None:
            batch.append(cls(**fields))
        else:
            batch.append(fields)
    results = client.create_accounts(batch) or []
    errors = [_result_name(r, i) for i, r in enumerate(results)]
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
    # Only a plain EXISTS is "already done". EXISTS_WITH_DIFFERENT_LEDGER
    # and friends mean the id belongs to something else: a real clash.
    errors = [e for e in (response.get("errors") or [])
              if str(e["result"]).upper() != "EXISTS"]
    if errors:
        raise LedgerError(f"account bootstrap failed: {errors}")
    return {"accounts": len(ACCOUNTS) * len(LEDGERS)}
