"""Phase 97 — Portuguese invoicing bridge (DDPortugal BRD §5.9 FIN-07)."""
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.operator_tools.pt_invoicing import (  # noqa: E402
    FINAL_CONSUMER_NIF, InvoicingError, InvoiceLine, PTInvoice,
    SeriesRegister, to_csv, to_moloni_json, validate_pt_nif)

# Real-format PT NIFs with valid checksums (computed).
SELLER_NIF = "501234567"      # fails → test uses computed ones below


def _make_nif(prefix8: str) -> str:
    total = sum(int(prefix8[i]) * (9 - i) for i in range(8))
    check = 11 - (total % 11)
    return prefix8 + str(0 if check >= 10 else check)


SELLER = _make_nif("50123456")
CUSTOMER = _make_nif("20123456")


def _line():
    return InvoiceLine("Airport transfer — LIS → Cascais",
                       Decimal("1"), 8500, 2300)


def _invoice(reg, **over):
    kw = dict(series="FT 2027", number=reg.issue_number("FT 2027"),
              issued_on=date(2027, 8, 1), seller_nif=SELLER,
              customer_nif=CUSTOMER, customer_name="Hotel Ritz Lda",
              lines=(_line(),), reference="BKG-1001")
    kw.update(over)
    return PTInvoice(**kw)


class TestNIF:
    def test_valid_nif_roundtrip(self):
        assert validate_pt_nif(SELLER) == SELLER

    def test_rejects_bad_checksum(self):
        bad = SELLER[:8] + str((int(SELLER[8]) + 1) % 10)
        with pytest.raises(InvoicingError):
            validate_pt_nif(bad)

    def test_rejects_format(self):
        for bad in ("", "123", "ABCDEFGHI", "401234567"):
            with pytest.raises(InvoicingError):
                validate_pt_nif(bad)


class TestSeries:
    def test_gapless_numbering(self):
        reg = SeriesRegister()
        reg.open_series("FT 2027")
        assert [reg.issue_number("FT 2027") for _ in range(3)] == [1, 2, 3]

    def test_unregistered_series_refused(self):
        reg = SeriesRegister()
        with pytest.raises(InvoicingError, match="registered"):
            reg.issue_number("FT 2027")

    def test_reopen_refused(self):
        reg = SeriesRegister()
        reg.open_series("FT 2027")
        with pytest.raises(InvoicingError):
            reg.open_series("FT 2027")


class TestInvoice:
    def test_totals_and_breakdown(self):
        reg = SeriesRegister(); reg.open_series("FT 2027")
        inv = _invoice(reg, lines=(
            _line(),
            InvoiceLine("Meet & greet", Decimal("1"), 1500, 2300),
            InvoiceLine("Child seat", Decimal("2"), 1000, 600),
        ))
        assert inv.document_id == "FT 2027/1"
        assert inv.net_total_minor == 12000
        assert inv.vat_total_minor == 1955 + 345 + 120
        assert inv.gross_total_minor == 12000 + 2420
        rates = {b["vat_rate_bp"]: b for b in inv.vat_breakdown()}
        assert rates[2300]["net_minor"] == 10000
        assert rates[600]["net_minor"] == 2000

    def test_vat_rounded_per_line(self):
        line = InvoiceLine("x", Decimal("3"), 333, 2300)  # 999*0.23
        assert line.net_minor == 999 and line.vat_minor == 230

    def test_eur_only(self):
        reg = SeriesRegister(); reg.open_series("FT 2027")
        with pytest.raises(InvoicingError, match="EUR-only"):
            _invoice(reg, currency="NGN")

    def test_final_consumer_nif_accepted(self):
        assert validate_pt_nif(FINAL_CONSUMER_NIF) == FINAL_CONSUMER_NIF


class TestExports:
    def test_moloni_shape(self):
        reg = SeriesRegister(); reg.open_series("FT 2027")
        payload = to_moloni_json(_invoice(reg))
        assert payload["document_id"] == "FT 2027/1"
        assert payload["seller_vat"] == SELLER
        assert payload["products"][0]["price"] == "85.00"
        assert payload["taxes"] == [
            {"rate": "23", "base": "85.00", "amount": "19.55"}]
        assert payload["gross_total"] == "104.55"

    def test_csv_lines(self):
        reg = SeriesRegister(); reg.open_series("FT 2027")
        text = to_csv(_invoice(reg))
        rows = text.strip().split("\n")
        assert rows[0].startswith("Document,Date")
        assert "FT 2027/1" in rows[1] and "23" in rows[1]
