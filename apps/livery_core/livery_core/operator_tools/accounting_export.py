"""QuickBooks / ADP export bridge (file-based, honest scope).

What this is: deterministic CSV exports shaped for QuickBooks Online's
standard invoice import and ADP's payroll batch import, so a tenant's
accountant gets the format they ask for by name.

What this is NOT: a live QuickBooks/ADP API sync. There are no OAuth
tokens here and no claim of delivery — the output is a file the
accountant imports. When a tenant needs live sync, that lands behind
an injected QBO client, not here.

Money rules (platform-wide): integer minor units in; formatted major
units out with an explicit Currency column; a batch mixing currencies
is REFUSED — EUR and NGN are never blended into one export.
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Iterable


class ExportError(ValueError):
    pass


@dataclass(frozen=True)
class InvoiceLine:
    description: str
    amount_minor: int


@dataclass(frozen=True)
class ExportInvoice:
    number: str
    customer: str
    invoice_date: date
    due_date: date
    currency: str
    lines: tuple[InvoiceLine, ...] = field(default_factory=tuple)

    @property
    def total_minor(self) -> int:
        return sum(l.amount_minor for l in self.lines)


@dataclass(frozen=True)
class PayoutEntry:
    employee_id: str
    employee_name: str
    pay_date: date
    regular_hours: Decimal
    earnings_minor: int
    currency: str


def _major(amount_minor: int) -> str:
    if not isinstance(amount_minor, int):
        raise ExportError("amounts must be integer minor units")
    return f"{Decimal(amount_minor) / 100:.2f}"


def _single_currency(rows: Iterable, label: str) -> str:
    currencies = {r.currency.upper() for r in rows}
    if not currencies:
        raise ExportError(f"empty {label} batch — nothing to export")
    if len(currencies) > 1:
        raise ExportError(
            f"mixed-currency {label} batch refused {sorted(currencies)} — "
            "export one currency per file; currencies are never blended")
    return currencies.pop()


def to_quickbooks_csv(invoices: Iterable[ExportInvoice]) -> str:
    """QBO invoice-import CSV: one row per invoice line, amounts in major
    units, explicit Currency column (QBO maps it to the customer currency)."""
    invs = list(invoices)
    ccy = _single_currency(invs, "invoice")
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["InvoiceNo", "Customer", "InvoiceDate", "DueDate",
                "ItemDescription", "ItemAmount", "Currency"])
    for inv in sorted(invs, key=lambda i: (i.invoice_date, i.number)):
        if not inv.lines:
            raise ExportError(f"invoice {inv.number!r} has no lines — "
                              "refusing to export a zero-content invoice")
        for line in inv.lines:
            w.writerow([inv.number, inv.customer,
                        inv.invoice_date.isoformat(), inv.due_date.isoformat(),
                        line.description, _major(line.amount_minor), ccy])
    return buf.getvalue()


def to_adp_csv(payouts: Iterable[PayoutEntry]) -> str:
    """ADP payroll batch CSV: one row per employee per pay date."""
    rows = list(payouts)
    ccy = _single_currency(rows, "payout")
    for r in rows:
        if r.regular_hours < 0:
            raise ExportError(f"negative hours for {r.employee_id!r}")
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["Employee ID", "Employee Name", "Pay Date",
                "Regular Hours", "Other Earnings", "Currency"])
    for r in sorted(rows, key=lambda x: (x.pay_date, x.employee_id)):
        w.writerow([r.employee_id, r.employee_name, r.pay_date.isoformat(),
                    str(r.regular_hours), _major(r.earnings_minor), ccy])
    return buf.getvalue()
