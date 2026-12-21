"""Phase 102 — agency growth & incentive programme (INC-01..04)."""
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.incentives import (  # noqa: E402
    CreditStatus, CreditWallet, GrowthTier, IncentiveError,
    IncentiveProgram, ServiceCredit, evaluate, growth_report)

PROG = IncentiveProgram(
    partner_ref="HOTEL-RITZ", period_start=date(2027, 1, 1),
    period_end=date(2027, 12, 31), baseline_minor=400_000_00,
    target_minor=500_000_00, currency="EUR",
    tiers=(GrowthTier("bronze", 1000, 500_00),
           GrowthTier("silver", 2500, 1500_00),
           GrowthTier("gold", 5000, 4000_00)))


class TestProgram:
    def test_validation(self):
        with pytest.raises(IncentiveError):
            IncentiveProgram(partner_ref="x", period_start=date(2027, 2, 1),
                             period_end=date(2027, 1, 1),
                             baseline_minor=0, target_minor=0,
                             currency="EUR",
                             tiers=(GrowthTier("a", 1000, 0),))
        with pytest.raises(IncentiveError):
            IncentiveProgram(partner_ref="x", period_start=date(2027, 1, 1),
                             period_end=date(2027, 12, 31),
                             baseline_minor=0, target_minor=0,
                             currency="EUR",
                             tiers=(GrowthTier("b", 2000, 0),
                                    GrowthTier("a", 1000, 0)))

    def test_tier_progression(self):
        # +12% over 400k = 448k → bronze only
        ev = evaluate(PROG, 448_000_00, on=date(2027, 6, 1))
        assert ev["tiers_reached"] == ["bronze"]
        assert ev["credit_earned_minor"] == 500_00
        # +55% → all tiers
        ev2 = evaluate(PROG, 620_000_00, on=date(2027, 6, 1))
        assert ev2["tiers_reached"] == ["bronze", "silver", "gold"]
        assert ev2["credit_earned_minor"] == 6000_00
        # below baseline → nothing
        assert evaluate(PROG, 300_000_00,
                        on=date(2027, 6, 1))["tiers_reached"] == []

    def test_no_baseline_rule_documented(self):
        prog = IncentiveProgram(partner_ref="NEW", period_start=date(2027, 1, 1),
                                period_end=date(2027, 12, 31),
                                baseline_minor=0, target_minor=100_000_00,
                                currency="EUR",
                                tiers=(GrowthTier("first", 5000, 100_00),))
        ev = evaluate(prog, 60_000_00, on=date(2027, 6, 1))
        assert ev["tiers_reached"] == ["first"]
        assert "no baseline" in ev["rule"]

    def test_progress_and_period_flag(self):
        ev = evaluate(PROG, 250_000_00, on=date(2028, 2, 1))
        assert ev["progress_to_target_pct"] == 50.0
        assert not ev["in_period"]


class TestCredits:
    def _wallet(self):
        w = CreditWallet()
        w.issue(ServiceCredit("cr-1", "HOTEL-RITZ", 500_00, "EUR",
                              "bronze", date(2027, 1, 15), date(2027, 7, 15)))
        return w

    def test_redeem_then_reuse_refused(self):
        w = self._wallet()
        w.redeem("cr-1", on=date(2027, 3, 1))
        with pytest.raises(IncentiveError, match="already redeemed"):
            w.redeem("cr-1", on=date(2027, 3, 2))

    def test_expired_credit_refused_loudly(self):
        w = self._wallet()
        with pytest.raises(IncentiveError, match="expired"):
            w.redeem("cr-1", on=date(2027, 8, 1))
        st = w.statement("HOTEL-RITZ", on=date(2027, 8, 2))
        assert st["totals_minor"] == {"expired": 500_00}

    def test_statement_auditable(self):
        w = self._wallet()
        w.redeem("cr-1", on=date(2027, 3, 1))
        st = w.statement("HOTEL-RITZ", on=date(2027, 3, 2))
        c = st["credits"][0]
        assert c.status == CreditStatus.REDEEMED
        assert c.redeemed_on == date(2027, 3, 1)

    def test_report_includes_wallet(self):
        w = self._wallet()
        rep = growth_report(PROG, 448_000_00, on=date(2027, 6, 1), wallet=w)
        assert rep["growth_vs_baseline_pct"] == pytest.approx(12.0)
        assert rep["credits"]["totals_minor"] == {"active": 500_00}
