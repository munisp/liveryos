"""Phase AO — cutover rehearsal harness + driver extras contract."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.adapters.transition.ga_adapter import (  # noqa: E402
    CanonicalBooking)
from livery_core.api.contract import driver_capture_extra  # noqa: E402
from livery_core.migration.rehearsal import (  # noqa: E402
    export_completeness, run_rehearsal, synthetic_ga_rows)


# --- AO-2 driver extras contract ----------------------------------------------

class FakeExtrasRepo:
    def __init__(self, currency="EUR"):
        self.currency = currency
        self.extras = {}

    def get_currency(self, tenant, ride_id):
        return None if ride_id == "missing" else self.currency

    def get_extras(self, tenant, ride_id):
        return self.extras.get(ride_id, [])

    def append_extra(self, tenant, ride_id, extra):
        self.extras.setdefault(ride_id, []).append(extra)


def test_capture_waiting_computed_and_totaled():
    repo = FakeExtrasRepo()
    r = driver_capture_extra(repo, tenant="t", ride_id="R1",
                             kind="waiting", waiting_minutes=15,
                             waiting_rate_minor=100)
    assert r["ok"] and r["data"]["amount_minor"] == 1500
    assert r["data"]["extras_total_minor"] == 1500
    # typed waiting amount is rejected by construction (no such param) —
    # and a bad minutes value refuses loudly
    r2 = driver_capture_extra(repo, tenant="t", ride_id="R1",
                              kind="waiting", waiting_minutes=0,
                              waiting_rate_minor=100)
    assert not r2["ok"] and "positive" in r2["error"]["message"]


def test_capture_cash_receipt_gate_and_currency_fence():
    repo = FakeExtrasRepo()
    r = driver_capture_extra(repo, tenant="t", ride_id="R1",
                             kind="tolls", amount_minor=6000)
    assert not r["ok"] and "receipt" in r["error"]["message"]
    r = driver_capture_extra(repo, tenant="t", ride_id="R1",
                             kind="tolls", amount_minor=6000,
                             receipt_ref="photo_7")
    assert r["ok"]
    # currency comes from the RIDE, never the request — a driver app
    # cannot inject a currency at all; and unknown rides are 404s
    r = driver_capture_extra(repo, tenant="t", ride_id="missing",
                             kind="tolls", amount_minor=100)
    assert not r["ok"] and r["error"]["code"] == "not_found"


def test_capture_duplicate_nonrepeatable_refused():
    repo = FakeExtrasRepo()
    driver_capture_extra(repo, tenant="t", ride_id="R1",
                         kind="parking", amount_minor=300)
    r = driver_capture_extra(repo, tenant="t", ride_id="R1",
                             kind="parking", amount_minor=300)
    assert not r["ok"] and "duplicate" in r["error"]["message"]
    # tolls repeat legitimately (multi-stop)
    assert driver_capture_extra(repo, tenant="t", ride_id="R1",
                                kind="tolls", amount_minor=100)["ok"]
    assert driver_capture_extra(repo, tenant="t", ride_id="R1",
                                kind="tolls", amount_minor=200)["ok"]


# --- AO-1 rehearsal harness ---------------------------------------------------

def test_export_completeness_scorecard():
    rows = synthetic_ga_rows(10)
    sc = export_completeness(rows)
    assert sc["verdict"] in ("PASS", "PASS_WITH_GAPS")
    assert sc["checks"]["coverage:reservation_ids"]
    assert sc["checks"]["coverage:pickup_datetimes"]
    assert export_completeness([])["verdict"] == "FAIL"


def test_full_rehearsal_verdict_go():
    full = synthetic_ga_rows(40)
    delta = [dict(r) for r in full]
    # realistic drift: two NEW bookings + one address change
    delta.append({"Res No": "GA-90001", "Account": "Hotel Lisboa 1",
                  "Passenger": "New Pax", "Date/Time": "12/20/2026 10:00",
                  "Pickup": "R. Nova 1", "Dropoff": "Airport",
                  "Vehicle Type": "sedan", "Status": "Confirmed",
                  "Total": "€30.00", "Ccy": "EUR"})
    delta.append({"Res No": "GA-90002", "Account": "Hotel Lisboa 2",
                  "Passenger": "New Pax 2", "Date/Time": "12/20/2026 11:00",
                  "Pickup": "R. Nova 2", "Dropoff": "Airport",
                  "Vehicle Type": "suv", "Status": "Confirmed",
                  "Total": "€55.00", "Ccy": "EUR"})
    delta[0]["Pickup"] = "R. Augusta 1 (door B), Lisboa"   # changed row
    from datetime import datetime, timezone
    native = CanonicalBooking(            # native sale during parallel run
        external_id="LIV-0001", customer="Direct", passenger="Native Pax",
        pickup_at=datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc),
        pickup_address="A", dropoff_address="B", service_class="sedan",
        status="QUOTED", quoted_minor=3000, currency="EUR",
        provenance="native")
    res = run_rehearsal(full, delta, tenant="lisboa_prime",
                        native_bookings=[native], clean_nights_required=7,
                        simulate_nights=7)
    assert res.verdict == "GO", res.checks
    assert res.checks["reimport_idempotent"]
    assert res.checks["delta_detected"]
    assert res.checks["clean_nights"] and res.clean_nights == 7
    assert res.completeness["price_coverage"] < 1.0     # quirk row unpriced
    # the two quirk rows quarantined with errors, never dropped silently
    assert res.batches[0].quarantined == 2


def test_rehearsal_catches_money_mismatch():
    full = synthetic_ga_rows(10)
    delta = [dict(r) for r in full]
    delta[0]["Total"] = "€999.99"          # GA side price drift
    res = run_rehearsal(full, delta, tenant="lisboa_prime",
                        clean_nights_required=7, simulate_nights=7)
    assert res.verdict == "NO-GO"
    assert not res.checks["no_money_mismatch"]
    assert res.clean_nights == 0
