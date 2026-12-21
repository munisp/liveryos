"""Phase 103 — concierge suppliers & experiences (CON-01..04)."""
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.concierge_catalog import (  # noqa: E402
    BookingStatus, Catalog, CatalogError, Experience, Supplier,
    SupplierStatus)

MON = date(2027, 9, 6)      # a Monday
TUE = MON + timedelta(days=1)


def _catalog(integrated=False):
    c = Catalog()
    c.register_supplier(Supplier("sup-1", "Lisbon Yachts", "yacht",
                                 "ops@lisyacht.example", "NET30",
                                 integrated=integrated))
    c.add_experience(Experience(
        "exp-1", "sup-1", "Sunset sail", "2h Tagus sunset",
        cost_minor=400_00, price_minor=650_00, currency="EUR",
        capacity_per_slot=8,
        available_weekdays=frozenset({0, 2, 4})))   # Mon/Wed/Fri
    return c


class TestSuppliers:
    def test_register_and_status(self):
        c = _catalog()
        s = c.set_supplier_status("sup-1", SupplierStatus.SUSPENDED)
        assert s.status == SupplierStatus.SUSPENDED
        with pytest.raises(CatalogError):
            c.set_supplier_status("ghost", SupplierStatus.ACTIVE)

    def test_category_and_duplicates(self):
        c = Catalog()
        with pytest.raises(CatalogError):
            Supplier("x", "Y", "spaceship", "c", "t")
        c.register_supplier(Supplier("s", "N", "golf", "c", "t"))
        with pytest.raises(CatalogError):
            c.register_supplier(Supplier("s", "N", "golf", "c", "t"))


class TestExperiences:
    def test_price_below_cost_refused(self):
        with pytest.raises(CatalogError, match="negative-margin"):
            Experience("e", "sup-1", "X", "d", 100, 50, "EUR")

    def test_booking_rules(self):
        c = _catalog()
        # available Monday
        b = c.book(booking_id="b1", experience_id="exp-1",
                   customer_ref="C1", when=MON, party_size=4)
        assert b.status == BookingStatus.CONFIRMED_INTERNAL
        assert "manual fulfillment" in b.fulfillment_note
        # Tuesday not offered
        with pytest.raises(CatalogError, match="not available"):
            c.book(booking_id="b2", experience_id="exp-1",
                   customer_ref="C1", when=TUE, party_size=2)
        # over capacity
        with pytest.raises(CatalogError, match="capacity"):
            c.book(booking_id="b3", experience_id="exp-1",
                   customer_ref="C1", when=MON, party_size=9)
        # idempotency
        with pytest.raises(CatalogError, match="idempotency"):
            c.book(booking_id="b1", experience_id="exp-1",
                   customer_ref="C1", when=MON, party_size=2)

    def test_suspended_supplier_unbookable(self):
        c = _catalog()
        c.set_supplier_status("sup-1", SupplierStatus.SUSPENDED)
        with pytest.raises(CatalogError, match="suspended"):
            c.book(booking_id="b1", experience_id="exp-1",
                   customer_ref="C1", when=MON, party_size=2)

    def test_integrated_supplier_marks_supplier_confirmed(self):
        c = _catalog(integrated=True)
        b = c.book(booking_id="b1", experience_id="exp-1",
                   customer_ref="C1", when=MON, party_size=2)
        assert b.status == BookingStatus.CONFIRMED_SUPPLIER


class TestFinancials:
    def test_contribution_and_margin(self):
        c = _catalog()
        c.book(booking_id="b1", experience_id="exp-1",
               customer_ref="C1", when=MON, party_size=4)
        out = c.financial_outcome("b1")
        assert out["revenue_minor"] == 2600_00
        assert out["supplier_cost_minor"] == 1600_00
        assert out["contribution_minor"] == 1000_00
        assert out["margin_pct"] == Decimal("38.46")

    def test_cross_sell_recorded(self):
        c = _catalog()
        offer = c.present_offer(offer_id="o1", booking_ref="BKG-1",
                                customer_ref="C1", experience_id="exp-1")
        assert offer["booking_ref"] == "BKG-1"
        with pytest.raises(CatalogError, match="duplicate"):
            c.present_offer(offer_id="o1", booking_ref="BKG-2",
                            customer_ref="C2", experience_id="exp-1")
        with pytest.raises(CatalogError):
            c.present_offer(offer_id="o2", booking_ref="B",
                            customer_ref="C", experience_id="ghost")
