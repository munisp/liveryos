"""Phase 100 — demand attribution (§6) + tenant data export (NFR-11)."""
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.attribution import (  # noqa: E402
    AttributionError, DemandOrigin, attribute_booking, commission_eligible)
from livery_core.operator_tools.data_export import (  # noqa: E402
    DataExporter, ExportError)

GO_LIVE = datetime(2027, 1, 1, tzinfo=timezone.utc)


class TestAttribution:
    def test_platform_channel(self):
        a = attribute_booking(booking_ref="B1", channel="website",
                              platform_go_live=GO_LIVE)
        assert a.origin == DemandOrigin.PLATFORM_GENERATED
        ok, why = commission_eligible(a)
        assert ok and "commissionable" in why

    def test_partner_referred(self):
        a = attribute_booking(booking_ref="B1", channel="partner_portal",
                              partner_ref="HOTEL-RITZ",
                              platform_go_live=GO_LIVE)
        assert a.origin == DemandOrigin.PARTNER_REFERRED
        assert commission_eligible(a)[0]

    def test_existing_business_no_commission(self):
        a = attribute_booking(
            booking_ref="B1", channel="phone",
            customer_first_seen=datetime(2026, 6, 1, tzinfo=timezone.utc),
            platform_go_live=GO_LIVE)
        assert a.origin == DemandOrigin.EXISTING_BUSINESS
        ok, why = commission_eligible(a)
        assert not ok and "not demand generation" in why

    def test_unknown_never_commissioned(self):
        a = attribute_booking(booking_ref="B1", channel="walk-in",
                              platform_go_live=GO_LIVE)
        assert a.origin == DemandOrigin.UNKNOWN
        ok, why = commission_eligible(a)
        assert not ok and "without attestation" in why

    def test_explicit_override_requires_actor_and_reason(self):
        with pytest.raises(AttributionError):
            attribute_booking(booking_ref="B1", channel="walk-in",
                              platform_go_live=GO_LIVE,
                              explicit_origin="existing_business")
        a = attribute_booking(booking_ref="B1", channel="walk-in",
                              platform_go_live=GO_LIVE,
                              explicit_origin="existing_business",
                              explicit_actor="owner",
                              explicit_reason="long-standing client")
        assert a.origin == DemandOrigin.EXISTING_BUSINESS
        assert not commission_eligible(a)[0]

    def test_bad_origin_refused(self):
        with pytest.raises(AttributionError):
            attribute_booking(booking_ref="B1", channel="x",
                              platform_go_live=GO_LIVE,
                              explicit_origin="free_money",
                              explicit_actor="a", explicit_reason="r")


class TestDataExport:
    def test_pack_and_manifest(self):
        e = DataExporter(tenant="ddportugal")
        e.add("bookings", [{"ref": "B1", "amount": 8500},
                           {"ref": "B2", "amount": 12000,
                            "currency": "EUR"}])
        e.add("customers", [{"id": "C1", "name": "Rui"}])
        out = e.finalize(at=datetime(2027, 9, 1, tzinfo=timezone.utc))
        files = out["files"]
        assert set(files) == {"bookings.csv", "customers.csv",
                              "manifest.json"}
        # union of columns, missing keys blank
        assert "amount,currency,ref" in files["bookings.csv"]
        m = out["manifest"]
        assert m["format"] == "liveryos-export/1"
        b = next(f for f in m["files"] if f["file"] == "bookings.csv")
        assert b["rows"] == 2 and len(b["sha256"]) == 64

    def test_deterministic(self):
        def build():
            e = DataExporter(tenant="t")
            e.add("x", [{"a": 2, "b": 1}, {"a": 1, "b": 2}])
            return e.finalize(at=datetime(2027, 9, 1,
                                          tzinfo=timezone.utc))["files"]
        assert build() == build()

    def test_validation(self):
        with pytest.raises(ExportError):
            DataExporter(tenant="")
        e = DataExporter(tenant="t")
        with pytest.raises(ExportError):
            e.add("bad/name", [{"a": 1}])
        with pytest.raises(ExportError):
            e.finalize()
        with pytest.raises(ExportError):
            DataExporter(tenant="t").add("empty", [])
