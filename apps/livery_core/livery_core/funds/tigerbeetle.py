"""TigerBeetle ledger adapter — the ledger of record.

Money is INTEGER MINOR UNITS (cents/centavos). Floats never cross this
boundary. Currencies are never converted or blended — every transfer
carries a ledger id (one ledger per currency) and the adapter refuses
cross-ledger transfers.

Atomicity: a capture that moves money from rider -> platform ->
operator is THREE legs of ONE linked chain. TigerBeetle's `linked`
flag makes the chain atomic: either every leg posts or none does.
Partial money movement is structurally impossible, not policy.

The adapter is transport-injected: tests use an in-memory transport,
production wires the TigerBeetle client. Without a transport the
adapter raises NotWiredLedgerError — it never pretends money moved.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Callable, Optional


class LedgerError(RuntimeError):
    pass


class NotWiredLedgerError(LedgerError):
    pass


# One ledger per currency — cross-currency transfers are REFUSED here.
LEDGERS = {"EUR": 1, "NGN": 2}

# Canonical platform accounts (TigerBeetle account ids are stable ints).
ACCOUNTS = {
    "rider_payable": 1001,
    "operator_receivable": 2001,
    "platform_revenue": 3001,
    "refund_reserve": 4001,
}

# TigerBeetle account ids are GLOBALLY unique across ledgers — ledger is
# a field, not a namespace. Posting NGN against the EUR account id would
# mix currencies inside one account, which this platform forbids. Every
# currency therefore gets its own id range: base + (ledger-1)*OFFSET.
LEDGER_OFFSET = 10000


def account_id_for(base: int, currency: str) -> int:
    """Ledger-namespaced account id for a canonical base account.

    EUR ids equal the base (1001, 2001, ...) for backwards
    compatibility; NGN ids live at base + 10000. A transfer can only
    reference ids inside its own ledger's range, so the currency
    discipline is enforced by construction, not by convention."""
    if currency not in LEDGERS:
        raise LedgerError(f"no ledger for currency {currency!r}")
    if base <= 0 or base >= LEDGER_OFFSET:
        raise LedgerError(f"base account id {base} out of range "
                          f"(1..{LEDGER_OFFSET - 1})")
    return base + (LEDGERS[currency] - 1) * LEDGER_OFFSET


@dataclass(frozen=True)
class Account:
    account_id: int
    ledger: str                   # currency code
    code: int                     # account class (100=liability, 200=asset...)

    def __post_init__(self):
        if self.ledger not in LEDGERS:
            raise LedgerError(f"no ledger for currency {self.ledger!r}")
        if self.account_id <= 0:
            raise LedgerError("account_id must be positive")


@dataclass(frozen=True)
class Transfer:
    transfer_id: str              # deterministic id -> idempotent retries
    debit_account: int
    credit_account: int
    amount_minor: int             # integer minor units, ALWAYS
    ledger: str
    code: int                     # transfer reason code
    linked: bool = False          # part of an atomic chain?

    def __post_init__(self):
        if not isinstance(self.amount_minor, int):
            raise LedgerError("amount must be integer minor units — "
                              "a float in the ledger is a finding")
        if self.amount_minor <= 0:
            raise LedgerError("amount must be positive")
        if self.ledger not in LEDGERS:
            raise LedgerError(f"no ledger for currency {self.ledger!r}")
        if self.debit_account == self.credit_account:
            raise LedgerError("debit and credit account must differ")


def transfer_id_for(saga_id: str, step: str, leg: int) -> str:
    """Deterministic ids: retrying a step regenerates the SAME id, and
    TigerBeetle deduplicates on id — exactly-once by construction."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL,
                          f"liveryos:{saga_id}:{step}:{leg}"))


def linked_transfers(saga_id: str, step: str,
                     legs: tuple, currency: str) -> tuple:
    """Build an atomic chain: every leg except the last is `linked`.
    legs = ((debit, credit, amount_minor), ...)."""
    if not legs:
        raise LedgerError("a chain needs at least one leg")
    out = []
    for i, (debit, credit, amount) in enumerate(legs):
        out.append(Transfer(
            transfer_id=transfer_id_for(saga_id, step, i),
            debit_account=debit, credit_account=credit,
            amount_minor=amount, ledger=currency, code=10 + i,
            linked=(i < len(legs) - 1)))
    return tuple(out)


Transport = Callable[[dict], dict]
# transport(request_dict) -> response_dict; production = TB client.


class LedgerAdapter:
    """Posts transfers to TigerBeetle over an injected transport."""

    def __init__(self, transport: Optional[Transport] = None):
        self._transport = transport

    def post_chain(self, transfers: tuple) -> dict:
        """Post an atomic chain. Any failure means NOTHING posted
        (TigerBeetle linked semantics); the caller compensates the saga,
        never half the money."""
        if self._transport is None:
            raise NotWiredLedgerError(
                "no TigerBeetle transport wired — refusing to pretend "
                "money moved. Wire the client or route to an operator.")
        ledgers = {t.ledger for t in transfers}
        if len(ledgers) != 1:
            raise LedgerError("cross-currency chains are refused — "
                              "currencies are never blended")
        ledger = next(iter(ledgers))
        for t in transfers:
            for account in (t.debit_account, t.credit_account):
                if not (account_id_for(1, ledger) <= account
                        < account_id_for(1, ledger) + LEDGER_OFFSET):
                    raise LedgerError(
                        f"account {account} is outside the {ledger} "
                        f"ledger's id range — refusing a cross-ledger "
                        f"posting (currencies are never blended)")
        request = {"operation": "create_transfers",
                   "transfers": [{
                       "id": t.transfer_id,
                       "debit_account_id": t.debit_account,
                       "credit_account_id": t.credit_account,
                       "amount": t.amount_minor,
                       "ledger": LEDGERS[t.ledger],
                       "code": t.code,
                       "linked": t.linked,
                   } for t in transfers]}
        response = self._transport(request)
        errors = response.get("errors") or []
        if errors:
            raise LedgerError(
                f"ledger rejected chain: {errors} — no leg posted "
                f"(atomic), saga must compensate upstream")
        return {"posted": len(transfers)}

    def balance(self, account_id: int) -> int:
        if self._transport is None:
            raise NotWiredLedgerError("no TigerBeetle transport wired")
        response = self._transport({"operation": "lookup_accounts",
                                    "accounts": [account_id]})
        accounts = response.get("accounts") or []
        if not accounts:
            raise LedgerError(f"account {account_id} not found")
        a = accounts[0]
        return int(a["credits_posted"]) - int(a["debits_posted"])
