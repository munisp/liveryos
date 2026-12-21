"""Phase 105 — billing-close wiring (FIN-03/05, KPI-03/04/05)."""
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.profitability import ContributionPolicy, CostLedger  # noqa: E402
from livery_core.profitability.close import (  # noqa: E402
    PROJECTION_COLUMNS, BillingCloser, CloseError, RideSnapshot)

T0 = datetime(2027, 10, 1, 12, 0, tzinfo=timezone.utc)
CLOSE_DAY = date(2027, 10, 2)
POLICY = ContributionPolicy(version="ddpt-2026-01")


def _closer():
    ledger = CostLedger()
    e = ledger.record(actor="ops", at=T0, booking_ref="B1",
                      category="driver", amount_minor=6000,
                      currency="EUR")
    ledger.approve(e.entry_id, actor="fin", reason="ok", at=T0)
    e2 = ledger.record(actor="ops", at=T0, booking_ref="B1",
                       category="fuel", amount_minor=4200,
                       currency="EUR")
    ledger.approve(e2.entry_id, actor="fin", reason="ok", at=T0)
    # draft cost must NOT enter the close
    ledger.record(actor="ops", at=T0, booking_ref="B1",
                  category="tolls", amount_minor=300, currency="EUR")
    return BillingCloser(ledger=ledger, policy=POLICY)


def _ride(**over):
    kw = dict(booking_ref="B1", status="INVOICED", currency="EUR",
              final_minor=45000, tenant="ddportugal",
              commission_minor=4500, partner_ref="HOTEL-RITZ",
              channel="partner_portal", demand_origin="partner_referred",
              vehicle_ref="12-AB-34", chauffeur_ref="drv-7")
    kw.update(over)
    return RideSnapshot(**kw)


class TestClose:
    def test_projection_matches_020_schema(self):
        row = _closer().close(_ride(), allocated_minor=3000,
                              closed_on=CLOSE_DAY)
        assert tuple(row.keys()) == PROJECTION_COLUMNS
        assert row["direct_costs_minor"] == 10200
        assert row["contribution_minor"] == 45000 - 4500 - 10200 - 3000
        assert row["policy_version"] == "ddpt-2026-01"
        assert row["demand_origin"] == "partner_referred"

    def test_only_completed_or_invoiced_closable(self):
        for status in ("QUOTED", "EN_ROUTE", "CANCELLED"):
            with pytest.raises(CloseError, match=status):
                _closer().close(_ride(status=status), closed_on=CLOSE_DAY)
        row = _closer().close(_ride(status="COMPLETED"),
                              closed_on=CLOSE_DAY)
        assert row["booking_ref"] == "B1"

    def test_idempotent_same_inputs(self):
        c = _closer()
        r1 = c.close(_ride(), allocated_minor=3000, closed_on=CLOSE_DAY)
        r2 = c.close(_ride(), allocated_minor=3000, closed_on=CLOSE_DAY)
        assert r1 == r2

    def test_conflicting_reclose_refused(self):
        c = _closer()
        c.close(_ride(), allocated_minor=3000, closed_on=CLOSE_DAY)
        with pytest.raises(CloseError, match="refusing to overwrite"):
            c.close(_ride(final_minor=46000), allocated_minor=3000,
                    closed_on=CLOSE_DAY)

    def test_projection_rows_sorted(self):
        c = _closer()
        c.close(_ride(), closed_on=CLOSE_DAY)
        c.close(_ride(booking_ref="B0", final_minor=1000),
                closed_on=CLOSE_DAY)
        rows = c.projection_rows()
        assert [r["booking_ref"] for r in rows] == ["B0", "B1"]

    def test_margin_as_string_pct(self):
        row = _closer().close(_ride(), allocated_minor=3000,
                              closed_on=CLOSE_DAY)
        assert row["margin_pct"] == "60.67"
