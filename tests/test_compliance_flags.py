"""Compliance sweep: every chauffeur gets a Compliance Valid flag, verified
documents count, alerts go to Fleet Managers."""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "apps" / "livery_core"))

from livery_core.adapters.compliance import (  # noqa: E402
    alert_recipients, build_records, sweep, validity_flags, verified_expiries)
from livery_core.dispatch.doctype.livery_driver_document.livery_driver_document import (  # noqa: E402
    driver_update)

TODAY = date(2026, 12, 31)


def _drv(name, lic, med):
    return {"name": name, "expiry_date": lic, "livery_medical_expiry": med,
            "livery_market": "PT"}


def test_every_driver_flagged():
    drivers = [_drv("A", date(2028, 1, 1), date(2028, 1, 1)),      # in date
               _drv("B", date(2028, 1, 1), date(2027, 1, 10)),     # expiring
               _drv("C", date(2026, 1, 1), date(2028, 1, 1)),      # expired
               _drv("D", None, date(2028, 1, 1))]                  # missing
    flags = validity_flags(sweep(build_records(drivers), TODAY))
    assert flags == {"A": 1, "B": 1, "C": 0, "D": 0}


def test_verified_document_wins_over_driver_date():
    drivers = [_drv("C", date(2026, 1, 1), date(2028, 1, 1))]
    docs = [{"driver_id": "C", "kind": "licence", "expiry_date": date(2029, 5, 1),
             "verification": "VERIFIED"}]
    flags = validity_flags(sweep(build_records(drivers, docs), TODAY))
    assert flags == {"C": 1}


def test_unverified_document_never_counts():
    docs = [{"driver_id": "C", "kind": "licence", "expiry_date": date(2029, 5, 1),
             "verification": v} for v in ("PENDING", "REJECTED", None)]
    assert verified_expiries(docs) == {}
    drivers = [_drv("C", None, date(2028, 1, 1))]
    assert validity_flags(sweep(build_records(drivers, docs), TODAY)) == {"C": 0}


def test_latest_verified_expiry_used():
    docs = [{"driver_id": "A", "kind": "medical", "expiry_date": d,
             "verification": "VERIFIED"} for d in (date(2027, 2, 1), date(2028, 2, 1))]
    assert verified_expiries(docs)["A"]["medical"] == date(2028, 2, 1)


def test_driver_update_from_document():
    assert driver_update("licence", "VERIFIED", date(2029, 1, 1)) == {
        "expiry_date": date(2029, 1, 1)}
    assert driver_update("medical", "VERIFIED", date(2029, 1, 1)) == {
        "livery_medical_expiry": date(2029, 1, 1)}
    assert driver_update("licence", "PENDING", date(2029, 1, 1)) is None
    assert driver_update("licence", "VERIFIED", None) is None


def test_alerts_go_to_fleet_managers():
    assert alert_recipients(["b@x.pt", "a@x.pt", "Administrator"]) == ["a@x.pt", "b@x.pt"]
    assert alert_recipients([]) == ["Administrator"]


def test_sweep_leaves_the_transaction_to_its_caller():
    # The scheduler commits after the job; a caller (e.g. a check that rolls back) keeps its own transaction.
    src = (Path(__file__).resolve().parent.parent / "apps" / "livery_core" / "livery_core" / "adapters"
           / "compliance.py").read_text()
    assert "db.commit(" not in src
