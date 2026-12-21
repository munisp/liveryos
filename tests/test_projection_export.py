"""Phase 112 — multi-tenant projection feed export (LO side)."""
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.profitability.close import PROJECTION_COLUMNS  # noqa: E402
from livery_core.projection_export import (  # noqa: E402
    FORMAT, FeedError, export_contributions)

T0 = datetime(2027, 12, 10, 12, 0, tzinfo=timezone.utc)


def _row(tenant, ref, contribution=36000):
    return dict(zip(PROJECTION_COLUMNS,
                    (tenant, ref, "2027-12-10", "EUR", 45000, 4500, 0,
                     6000, 3000, contribution, "66.67", "ddpt-2026-01",
                     "HOTEL", "website", "platform_generated", "V1", "D1")))


class TestExport:
    def test_multi_tenant_feed(self):
        feed = export_contributions(
            [_row("ddportugal", "B1"), _row("lagos-rides", "B2"),
             _row("ddportugal", "B0", contribution=1000)],
            generated_at=T0)
        assert feed["format"] == FORMAT
        assert [t["tenant"] for t in feed["tenants"]] == [
            "ddportugal", "lagos-rides"]
        ddpt = feed["tenants"][0]
        assert ddpt["rows"] == 2 and len(ddpt["sha256"]) == 64
        # per-tenant bookings sorted deterministically
        assert [b["booking_ref"] for b in ddpt["bookings"]] == ["B0", "B1"]

    def test_tenant_key_mandatory(self):
        with pytest.raises(FeedError, match="tenant key"):
            export_contributions([_row("", "B1")], generated_at=T0)

    def test_schema_columns_enforced(self):
        row = _row("t", "B1")
        del row["policy_version"]
        with pytest.raises(FeedError, match="missing columns"):
            export_contributions([row], generated_at=T0)

    def test_empty_and_naive_refused(self):
        with pytest.raises(FeedError, match="empty export"):
            export_contributions([], generated_at=T0)
        with pytest.raises(FeedError, match="timezone"):
            export_contributions([_row("t", "B1")],
                                 generated_at=datetime(2027, 12, 10))

    def test_deterministic(self):
        rows = [_row("a", "B2"), _row("b", "B1"), _row("a", "B1")]
        f1 = export_contributions(rows, generated_at=T0)
        f2 = export_contributions(list(reversed(rows)), generated_at=T0)
        assert f1 == f2
