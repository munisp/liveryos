"""Phase 93 — profitability engine (DDPortugal BRD §5.9, FIN-02/03/04)."""
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.profitability import (  # noqa: E402
    AllocationMethod, CostEntry, CostError, CostLedger, ContributionPolicy,
    OverheadPool, allocate_overheads, contribution_for_booking)
from livery_core.profitability.costs import CostStatus  # noqa: E402

T0 = datetime(2027, 4, 10, 12, 0, tzinfo=timezone.utc)
POLICY = ContributionPolicy(version="ddpt-2026-01")


def _approved(ledger, **kw):
    e = ledger.record(actor="ops", at=T0, **kw)
    return ledger.approve(e.entry_id, actor="finance",
                          reason="receipt checked", at=T0)


class TestCostLedger:
    def test_lifecycle_and_audit(self):
        l = CostLedger()
        e = l.record(actor="ops", at=T0, booking_ref="B1",
                     category="fuel", amount_minor=4200, currency="EUR",
                     evidence_ref="rcpt-9")
        assert e.status == CostStatus.DRAFT
        with pytest.raises(CostError):
            l.approve(e.entry_id, actor="f", reason="", at=T0)   # reason req.
        l.approve(e.entry_id, actor="f", reason="ok", at=T0)
        l.lock(e.entry_id, actor="f", reason="billing closed", at=T0)
        with pytest.raises(CostError):
            l.correct(e.entry_id, actor="f", reason="x", at=T0)  # locked
        actions = [a.action for a in l.audit]
        assert actions == ["record", "approved", "locked"]
        assert all(a.actor and a.at for a in l.audit)

    def test_reject_requires_reason(self):
        l = CostLedger()
        e = l.record(actor="ops", at=T0, booking_ref="B1",
                     category="tolls", amount_minor=300, currency="EUR")
        with pytest.raises(CostError):
            l.reject(e.entry_id, actor="f", reason="", at=T0)

    def test_correction_supersedes_never_edits(self):
        l = CostLedger()
        e = _approved(l, booking_ref="B1", category="fuel",
                      amount_minor=4200, currency="EUR")
        new = l.correct(e.entry_id, actor="f", reason="wrong pump price",
                        at=T0, amount_minor=4500)
        assert l._entries[e.entry_id].status == CostStatus.SUPERSEDED
        assert new.supersedes == e.entry_id
        assert new.status == CostStatus.DRAFT

    def test_approved_set_excludes_drafts_and_rejects_currency_mix(self):
        l = CostLedger()
        _approved(l, booking_ref="B1", category="fuel",
                  amount_minor=100, currency="EUR")
        l.record(actor="ops", at=T0, booking_ref="B1", category="tolls",
                 amount_minor=50, currency="EUR")           # draft, excluded
        _approved(l, booking_ref="B1", category="parking",
                  amount_minor=25, currency="NGN")          # wrong currency
        with pytest.raises(CostError, match="refusing to blend"):
            l.approved_for_booking("B1", "EUR")

    def test_validation(self):
        with pytest.raises(CostError):
            CostEntry(booking_ref="B", category="caviar",
                      amount_minor=1, currency="EUR")
        with pytest.raises(CostError):
            CostEntry(booking_ref="B", category="fuel",
                      amount_minor=-5, currency="EUR")

    def test_completeness(self):
        l = CostLedger()
        l.record(actor="ops", at=T0, booking_ref="B1", category="fuel",
                 amount_minor=1, currency="EUR")
        c = l.completeness("B1")
        assert not c["complete"] and c["draft_categories"] == ["fuel"]


class TestContribution:
    def test_formula_and_breakdown(self):
        l = CostLedger()
        _approved(l, booking_ref="B1", category="fuel",
                  amount_minor=4200, currency="EUR")
        _approved(l, booking_ref="B1", category="driver",
                  amount_minor=6000, currency="EUR")
        r = contribution_for_booking(
            booking_ref="B1", currency="EUR", revenue_minor=45000,
            commission_minor=4500, discounts_minor=0,
            approved_costs=l.approved_for_booking("B1", "EUR"),
            allocated_minor=3000, policy=POLICY)
        assert r.contribution_minor == 45000 - 4500 - 10200 - 3000
        assert r.margin_pct == Decimal("60.67")
        assert r.policy_version == "ddpt-2026-01"
        assert dict(r.cost_breakdown) == {"driver": 6000, "fuel": 4200}

    def test_zero_revenue_caveat(self):
        r = contribution_for_booking(
            booking_ref="B2", currency="EUR", revenue_minor=0,
            approved_costs=[], policy=POLICY)
        assert r.margin_pct == 0 and r.caveats

    def test_category_not_in_policy_refused(self):
        e = CostEntry(booking_ref="B1", category="other",
                      amount_minor=1, currency="EUR")
        e = e.__class__(**{**e.__dict__, "status": CostStatus.APPROVED})
        with pytest.raises(ContributionError := Exception):
            contribution_for_booking(
                booking_ref="B1", currency="EUR", revenue_minor=10,
                approved_costs=[e], policy=POLICY)

    def test_policy_base_validated(self):
        with pytest.raises(Exception):
            ContributionPolicy(version="x", commission_base=" vibes")


class TestAllocation:
    def _bookings(self):
        return [{"ref": "B1", "hours": 2, "km": 40},
                {"ref": "B2", "hours": 1, "km": 10},
                {"ref": "B3", "hours": 1, "km": 50}]

    def test_exact_penny_conservation_all_methods(self):
        pool = OverheadPool(label="April vehicles", amount_minor=10001,
                            currency="EUR", period="2027-04")
        for m in AllocationMethod:
            allocs = allocate_overheads(pool, self._bookings(), m)
            assert sum(a.amount_minor for a in allocs) == 10001, m

    def test_per_hour_weights(self):
        pool = OverheadPool(label="p", amount_minor=400, currency="EUR",
                            period="2027-04")
        allocs = {a.booking_ref: a.amount_minor
                  for a in allocate_overheads(
                      pool, self._bookings(), AllocationMethod.PER_HOUR)}
        assert allocs == {"B1": 200, "B2": 100, "B3": 100}

    def test_determinism_and_sorted_output(self):
        pool = OverheadPool(label="p", amount_minor=10, currency="EUR",
                            period="2027-04")
        a1 = allocate_overheads(pool, self._bookings(),
                                AllocationMethod.PER_BOOKING)
        a2 = allocate_overheads(pool, self._bookings(),
                                AllocationMethod.PER_BOOKING)
        assert a1 == a2
        assert [x.booking_ref for x in a1] == ["B1", "B2", "B3"]
        # 10/3 → largest remainder gives the extra penny deterministically
        assert sum(x.amount_minor for x in a1) == 10

    def test_zero_weights_refused_with_guidance(self):
        pool = OverheadPool(label="p", amount_minor=10, currency="EUR",
                            period="2027-04")
        with pytest.raises(AllocationError := Exception):
            allocate_overheads(pool, [{"ref": "B1", "hours": 0}],
                               AllocationMethod.PER_HOUR)
        with pytest.raises(Exception):
            allocate_overheads(pool, [], AllocationMethod.PER_BOOKING)
