"""Portuguese invoicing bridge (Phase 97) — DDPortugal BRD §5.9 FIN-07.

Honest scope: this module produces AT-shaped invoice documents (series +
sequential number, validated PT NIFs, per-line VAT with the breakdown
Portugal requires) and exports them in two forms:
  - to_moloni_json(): payload shaped for a Moloni/InvoiceXpress-class
    provider document-insert API, POSTed by the caller with THEIR
    provider credentials — this is not a live certified transmission;
  - to_csv(): the documented manual fallback (BRD workaround path).

Compliance notes (documented, not hidden):
- AT series must be registered by the operator; sequential numbering
  within a series is gapless by construction (SeriesRegister).
- Final-consumer sales use NIF 999999990 per PT convention.
- Money is integer minor units; VAT is rounded per line (PT practice).
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, ROUND_HALF_UP


class InvoicingError(ValueError):
    pass


FINAL_CONSUMER_NIF = "999999990"


def validate_pt_nif(nif: str) -> str:
    """PT NIF/NIPC mod-11 check. Returns the normalized 9-digit string
    or raises. (Same family as the PT NIPC check in kyc/.)"""
    s = (nif or "").strip().replace(" ", "")
    if not (len(s) == 9 and s.isdigit()):
        raise InvoicingError(f"NIF must be 9 digits, got {nif!r}")
    if s[0] not in "1235689":
        raise InvoicingError(f"invalid NIF leading digit in {nif!r}")
    total = sum(int(s[i]) * (9 - i) for i in range(8))
    check = 11 - (total % 11)
    if check >= 10:
        check = 0
    if check != int(s[8]):
        raise InvoicingError(f"NIF checksum failed for {nif!r}")
    return s


@dataclass(frozen=True)
class InvoiceLine:
    description: str
    quantity: Decimal
    unit_minor: int
    vat_rate_bp: int          # e.g. 2300 = 23%

    def __post_init__(self):
        if not self.description:
            raise InvoicingError("line description required")
        if self.quantity <= 0:
            raise InvoicingError("quantity must be positive")
        if not isinstance(self.unit_minor, int) or self.unit_minor < 0:
            raise InvoicingError("unit price must be non-negative minor units")
        if self.vat_rate_bp < 0 or self.vat_rate_bp > 10000:
            raise InvoicingError("VAT rate out of range")

    @property
    def net_minor(self) -> int:
        return int((Decimal(self.unit_minor) * self.quantity)
                   .quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    @property
    def vat_minor(self) -> int:
        return int((Decimal(self.net_minor) * self.vat_rate_bp / 10000)
                   .quantize(Decimal("1"), rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class PTInvoice:
    series: str
    number: int                 # sequential within series, from register
    issued_on: date
    seller_nif: str
    customer_nif: str
    customer_name: str
    lines: tuple[InvoiceLine, ...]
    currency: str = "EUR"
    reference: str = ""         # booking ref / external reference

    def __post_init__(self):
        validate_pt_nif(self.seller_nif)
        validate_pt_nif(self.customer_nif)
        if not self.lines:
            raise InvoicingError("invoice needs at least one line")
        if self.currency != "EUR":
            raise InvoicingError(
                "PT invoicing bridge is EUR-only (AT context); "
                f"got {self.currency!r}")
        if self.number < 1:
            raise InvoicingError("sequence number must be >= 1")

    @property
    def document_id(self) -> str:
        return f"{self.series}/{self.number}"

    @property
    def net_total_minor(self) -> int:
        return sum(l.net_minor for l in self.lines)

    @property
    def vat_total_minor(self) -> int:
        return sum(l.vat_minor for l in self.lines)

    @property
    def gross_total_minor(self) -> int:
        return self.net_total_minor + self.vat_total_minor

    def vat_breakdown(self) -> list[dict]:
        by_rate: dict[int, list[int]] = {}
        for l in self.lines:
            by_rate.setdefault(l.vat_rate_bp, [0, 0])
            by_rate[l.vat_rate_bp][0] += l.net_minor
            by_rate[l.vat_rate_bp][1] += l.vat_minor
        return [{"vat_rate_bp": rate, "net_minor": v[0], "vat_minor": v[1]}
                for rate, v in sorted(by_rate.items())]


class SeriesRegister:
    """Gapless sequential numbering per series. A series is opened once;
    numbers are issued atomically in order — a gap in an AT series is a
    compliance finding, so this register simply makes gaps impossible."""

    def __init__(self) -> None:
        self._next: dict[str, int] = {}

    def open_series(self, series: str) -> None:
        if not series or "/" in series:
            raise InvoicingError(f"bad series name {series!r}")
        if series in self._next:
            raise InvoicingError(f"series {series!r} already open")
        self._next[series] = 1

    def issue_number(self, series: str) -> int:
        if series not in self._next:
            raise InvoicingError(
                f"series {series!r} not open — AT series must be "
                "registered before use")
        n = self._next[series]
        self._next[series] += 1
        return n

    def next_free(self, series: str) -> int:
        return self._next.get(series, 0)


def _major(minor: int) -> str:
    return f"{Decimal(minor) / 100:.2f}"


def to_moloni_json(inv: PTInvoice) -> dict:
    """Provider-shaped payload (Moloni/InvoiceXpress document-insert
    class). Caller POSTs with provider credentials."""
    return {
        "document_set": inv.series,
        "number": inv.number,
        "document_id": inv.document_id,
        "date": inv.issued_on.isoformat(),
        "seller_vat": inv.seller_nif,
        "customer": {"vat": inv.customer_nif, "name": inv.customer_name},
        "currency": "EUR",
        "our_reference": inv.reference,
        "products": [
            {"name": l.description,
             "qty": str(l.quantity),
             "price": _major(l.unit_minor),
             "vat_rate": str(Decimal(l.vat_rate_bp) / 100)}
            for l in inv.lines
        ],
        "taxes": [
            {"rate": str(Decimal(b["vat_rate_bp"]) / 100),
             "base": _major(b["net_minor"]),
             "amount": _major(b["vat_minor"])}
            for b in inv.vat_breakdown()
        ],
        "net_total": _major(inv.net_total_minor),
        "tax_total": _major(inv.vat_total_minor),
        "gross_total": _major(inv.gross_total_minor),
    }


def to_csv(inv: PTInvoice) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["Document", "Date", "Seller NIF", "Customer NIF",
                "Customer", "Description", "Qty", "Unit Price",
                "Net", "VAT Rate %", "VAT", "Gross"])
    for l in inv.lines:
        w.writerow([inv.document_id, inv.issued_on.isoformat(),
                    inv.seller_nif, inv.customer_nif, inv.customer_name,
                    l.description, str(l.quantity), _major(l.unit_minor),
                    _major(l.net_minor), str(Decimal(l.vat_rate_bp) / 100),
                    _major(l.vat_minor), _major(l.net_minor + l.vat_minor)])
    return buf.getvalue()
