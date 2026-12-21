"""Phase 95 — fleet master data (DDPortugal BRD §5.7, FLT-01/03/04)."""
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.fleet import (  # noqa: E402
    FleetError, VehicleDocument, VehicleProfile, VehicleStatus,
    utilisation_report)

T0 = datetime(2027, 6, 1, 0, 0, tzinfo=timezone.utc)


def _vehicle():
    return VehicleProfile(registration="12-AB-34", category="sedan",
                          capacity=4, features=frozenset({"wifi", "water"}))


class TestProfile:
    def test_validation(self):
        with pytest.raises(FleetError):
            VehicleProfile(registration="", category="sedan", capacity=4)
        with pytest.raises(FleetError):
            VehicleProfile(registration="X", category="sedan", capacity=0)
        with pytest.raises(FleetError):
            VehicleDocument(kind="carnet", expires_on=date(2027, 1, 1))

    def test_status_transitions_guarded_and_audited(self):
        v = _vehicle()
        v.set_status(VehicleStatus.MAINTENANCE, actor="ops", reason="svc",
                     at=T0)
        v.set_status(VehicleStatus.ACTIVE, actor="ops", reason="done", at=T0)
        with pytest.raises(FleetError):
            v.set_status(VehicleStatus.ACTIVE, actor="ops", reason="", at=T0)
        v.set_status(VehicleStatus.DECOMMISSIONED, actor="owner",
                     reason="end of lease", at=T0)
        with pytest.raises(FleetError, match="terminal"):
            v.set_status(VehicleStatus.ACTIVE, actor="ops", reason="", at=T0)
        assert [a.action for a in v.audit] == [
            "status:maintenance", "status:active", "status:decommissioned"]

    def test_decommission_requires_reason(self):
        v = _vehicle()
        with pytest.raises(FleetError):
            v.set_status(VehicleStatus.DECOMMISSIONED, actor="o", reason="",
                         at=T0)


class TestDocuments:
    def test_expired_vs_expiring_split(self):
        v = _vehicle()
        v.add_document(VehicleDocument("insurance", date(2027, 5, 1)),
                       actor="ops", at=T0)                      # expired
        v.add_document(VehicleDocument("inspection", date(2027, 6, 20)),
                       actor="ops", at=T0)                      # expiring
        v.add_document(VehicleDocument("registration", date(2028, 1, 1)),
                       actor="ops", at=T0)                      # fine
        rep = v.document_report(on=date(2027, 6, 10), remind_within_days=30)
        assert [d.kind for d in rep["expired"]] == ["insurance"]
        assert [d.kind for d in rep["expiring"]] == ["inspection"]
        assert not rep["road_legal"]

    def test_road_legal_when_clean(self):
        v = _vehicle()
        v.add_document(VehicleDocument("insurance", date(2028, 1, 1)),
                       actor="ops", at=T0)
        rep = v.document_report(on=date(2027, 6, 10))
        assert rep["road_legal"] and not rep["expired"] and not rep["expiring"]


class TestUtilisation:
    def test_basic_math_with_overlap_merged(self):
        rep = utilisation_report(
            "12-AB-34", T0, T0 + timedelta(hours=10),
            booked=[(T0 + timedelta(hours=1), T0 + timedelta(hours=3)),
                    (T0 + timedelta(hours=2), T0 + timedelta(hours=4))],
            maintenance=[(T0 + timedelta(hours=8),
                          T0 + timedelta(hours=9))])
        # booked merged = 3h, maintenance = 1h → busy 4h of 10h
        assert rep["downtime_minutes"] == 60
        assert rep["booked_or_down_minutes"] == 240
        assert rep["available_minutes"] == 360
        assert rep["utilisation_pct"] == 30.0

    def test_clipping_to_window(self):
        rep = utilisation_report(
            "V", T0, T0 + timedelta(hours=2),
            booked=[(T0 - timedelta(hours=1), T0 + timedelta(minutes=30))],
            maintenance=[])
        assert rep["booked_or_down_minutes"] == 30
        assert rep["available_minutes"] == 90

    def test_empty_window_refused(self):
        with pytest.raises(FleetError):
            utilisation_report("V", T0, T0, [], [])
