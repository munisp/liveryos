"""Reconciliation — ledger vs payment provider, every settlement batch.

The rule that protects confidence: reconciliation REPORTS, it never
auto-corrects money. A discrepancy is a human-reviewed event with
evidence attached. Code that silently "fixes" money is how platforms
lose their license and their operators.
"""

from __future__ import annotations

from dataclasses import dataclass


class ReconciliationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Statement:
    """One line from the payment provider's settlement report."""
    reference: str                # PSP reference == saga/booking id
    amount_minor: int
    currency: str
    kind: str                     # "capture" | "payout" | "refund" | "fee"

    def __post_init__(self):
        if not isinstance(self.amount_minor, int):
            raise ReconciliationError("statement amounts are integer "
                                      "minor units, never floats")


@dataclass(frozen=True)
class Discrepancy:
    reference: str
    kind: str                     # "missing_in_ledger" | "missing_in_psp"
                                  # | "amount_mismatch" | "currency_mismatch"
    ledger_minor: int
    psp_minor: int
    detail: str


@dataclass(frozen=True)
class ReconciliationReport:
    matched: int
    discrepancies: tuple
    balanced: bool


class Reconciler:
    """Diffs a PSP settlement statement batch against ledger records."""

    def reconcile(self, *, ledger_entries: dict, statements: tuple
                  ) -> ReconciliationReport:
        """ledger_entries: reference -> (amount_minor, currency).
        Never mutates anything — pure diff."""
        discrepancies = []
        matched = 0
        seen = set()
        for st in statements:
            seen.add(st.reference)
            entry = ledger_entries.get(st.reference)
            if entry is None:
                discrepancies.append(Discrepancy(
                    st.reference, "missing_in_ledger", 0,
                    st.amount_minor,
                    "PSP reports money the ledger never recorded — "
                    "investigate BEFORE any payout"))
                continue
            amount, currency = entry
            if currency != st.currency:
                discrepancies.append(Discrepancy(
                    st.reference, "currency_mismatch", amount,
                    st.amount_minor,
                    f"ledger={currency} psp={st.currency} — currencies "
                    f"are never blended; this indicates a wiring bug"))
                continue
            if amount != st.amount_minor:
                discrepancies.append(Discrepancy(
                    st.reference, "amount_mismatch", amount,
                    st.amount_minor,
                    f"delta={st.amount_minor - amount} minor units"))
                continue
            matched += 1
        for ref, (amount, currency) in ledger_entries.items():
            if ref not in seen:
                discrepancies.append(Discrepancy(
                    ref, "missing_in_psp", amount, 0,
                    "ledger recorded money the PSP did not settle — "
                    "possible orphaned capture"))
        return ReconciliationReport(
            matched=matched, discrepancies=tuple(discrepancies),
            balanced=(not discrepancies))
