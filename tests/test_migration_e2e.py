"""Phase 81 — whole-tenant migration rehearsal: bookings + drivers +
affiliates + cutover gate, one GO/NO-GO verdict."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_frappe  # noqa: E402
from livery_core.migration.e2e import rehearse_tenant  # noqa: E402
from livery_core.migration.rehearsal import synthetic_ga_rows  # noqa: E402


def _fr():
    return fake_frappe.make_frappe()


DRIVERS = [
    {"name": "Adaeze Okafor", "phone": "+2348011112222", "license_no": "NG-LAG-001",
     "license_expiry": "2027-06-01", "medical_expiry": "2027-01-15",
     "vehicle_plate": "LAG-123-AA", "vehicle_class": "sedan"},
    {"name": "Chidi Eze", "phone": "+2348033334444", "license_no": "NG-LAG-002",
     "license_expiry": "2027-03-10", "medical_expiry": "2026-12-20",
     "vehicle_plate": "LAG-456-BB", "vehicle_class": "suv"},
]

AFFILIATES = [
    {"company": "Lagos Executive Rides", "code": "LER", "direction": "farm_out",
     "split_pct": "82.5", "currency": "NGN"},
    {"company": "Abuja Premium Cars", "code": "APC", "direction": "both",
     "split_pct": "80", "currency": "NGN"},
]


def _rows():
    full = synthetic_ga_rows(40, tenant_currency="NGN")
    # Next-day export: same rows + one NEW booking. Any drift on an
    # EXISTING row (money or status) correctly fails the reconcile — that
    # is the gate working, so the clean rehearsal keeps drift to new rows.
    delta = [dict(r) for r in full]
    delta[0] = dict(delta[0], **{"Res No": "GA-99999"})
    return full, delta


def test_full_tenant_rehearsal_go():
    fr = _fr()
    full, delta = _rows()
    res = rehearse_tenant(tenant="lagos_prime", market="NG",
                          booking_rows_full=full, booking_rows_delta=delta,
                          driver_rows=DRIVERS, affiliate_rows=AFFILIATES,
                          fr=fr)
    s = res.summary()
    assert res.verdict == "GO", s
    assert all(res.checks.values()), s["checks"]
    # Bookings plane evidence
    assert res.bookings.clean_nights >= 7
    assert res.gate["go"]
    # Supply planes landed as masters
    assert len(fr.get_all("Driver", filters={})) == 2
    assert len(fr.get_all("Supplier", filters={})) == 2
    # Idempotency proofs
    assert res.drivers_rerun.skipped_existing == 2
    assert res.affiliates_rerun.skipped_existing == 2
    # Named checks — every one present and true
    for name in ("bookings_plane", "cutover_gate", "drivers_loaded",
                 "drivers_quarantine_clean", "drivers_idempotent",
                 "affiliates_loaded", "affiliates_quarantine_clean",
                 "affiliates_idempotent"):
        assert res.checks[name], name


def test_full_tenant_rehearsal_no_go_on_bad_driver_row():
    fr = _fr()
    full, delta = _rows()
    bad_drivers = DRIVERS + [
        {"name": "No Key"},  # no license_no AND no phone -> no deterministic key
        {"name": "Bad Date", "phone": "+2348055556666",
         "license_expiry": "01/06/2027"},  # locale format -> quarantine
    ]
    res = rehearse_tenant(tenant="lagos_prime", market="NG",
                          booking_rows_full=full, booking_rows_delta=delta,
                          driver_rows=bad_drivers, affiliate_rows=AFFILIATES,
                          fr=fr)
    assert res.verdict == "NO-GO"
    assert not res.checks["drivers_quarantine_clean"]
    # The bad row is named, never silently dropped.
    assert len(res.drivers.quarantined) == 2  # missing key + locale date
    s = res.summary()
    assert s["verdict"] == "NO-GO"
    assert s["drivers"]["quarantined"] == 2


def test_full_tenant_rehearsal_no_go_on_bad_affiliate():
    fr = _fr()
    full, delta = _rows()
    bad = AFFILIATES + [{"company": "Shady Rides", "code": "SHD",
                         "direction": "farm_out", "split_pct": "150"}]
    res = rehearse_tenant(tenant="lagos_prime", market="NG",
                          booking_rows_full=full, booking_rows_delta=delta,
                          driver_rows=DRIVERS, affiliate_rows=bad,
                          fr=fr)
    assert res.verdict == "NO-GO"
    assert not res.checks["affiliates_quarantine_clean"]
    assert len(res.affiliates.quarantined) == 1
