"""Tranche BD — driver masters import + payment re-capture campaign."""

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402

import fake_frappe  # noqa: E402
from livery_core.migration.masters import import_drivers  # noqa: E402
from livery_core.funds.recapture import (  # noqa: E402
    RECAPTURE_TARGET, RecaptureError, RecaptureUnsupported,
    campaign_report, mark_captured, mark_clicked, resolve_method,
    sign_token, start_campaign,
)


def _fr():
    return fake_frappe.make_frappe()


DRIVERS = [
    {"name": "João Silva", "phone": "+351912345678", "license_no": "PT-12345",
     "license_expiry": "2027-06-01", "medical_expiry": "2027-01-15",
     "vehicle_plate": "12-AB-34", "vehicle_class": "sedan"},
    {"name": "Maria Costa", "phone": "+351917654321", "license_no": "PT-67890",
     "license_expiry": "2027-03-10", "medical_expiry": "2026-12-20",
     "vehicle_plate": "56-CD-78", "vehicle_class": "suv"},
]


def test_import_drivers_creates_masters_with_machine_readable_expiry():
    fr = _fr()
    rep = import_drivers(DRIVERS, tenant="lisboa_prime", market="PT",
                         batch_id="b1", today=date(2026, 12, 12), fr=fr)
    assert rep.ok
    assert rep.created == 2
    docs = fr.get_all("Driver", filters={})
    assert len(docs) == 2
    d = [x for x in docs if x.name == "GA-lisboa_prime-PT-12345"][0]
    assert d.license_expiry_date == "2027-06-01"
    assert d.livery_medical_expiry == "2027-01-15"
    assert d.livery_market == "PT"
    assert d.livery_vehicle_plate == "12-AB-34"
    assert d.livery_compliance_valid == 1
    assert d.livery_migration_batch == "b1"


def test_import_drivers_idempotent():
    fr = _fr()
    import_drivers(DRIVERS, tenant="lisboa_prime", market="PT", fr=fr)
    rep = import_drivers(DRIVERS, tenant="lisboa_prime", market="PT", fr=fr)
    assert rep.created == 0 and rep.skipped_existing == 2
    assert len(fr.get_all("Driver", filters={})) == 2


def test_import_drivers_quarantines_bad_dates_never_guesses():
    fr = _fr()
    rows = [dict(DRIVERS[0], license_expiry="06/01/2027")]  # locale format
    rep = import_drivers(rows, tenant="lisboa_prime", market="PT", fr=fr)
    assert rep.created == 0
    assert len(rep.quarantined) == 1
    assert "not ISO" in rep.quarantined[0].error
    assert len(fr.get_all("Driver", filters={})) == 0


def test_import_drivers_expired_license_flagged_non_compliant():
    fr = _fr()
    rows = [dict(DRIVERS[0], license_expiry="2026-01-01")]
    rep = import_drivers(rows, tenant="lisboa_prime", market="PT",
                         today=date(2026, 12, 12), fr=fr)
    assert rep.created == 1
    d = fr.get_all("Driver", filters={})[0]
    assert d.livery_compliance_valid == 0


def test_import_drivers_requires_deterministic_key():
    fr = _fr()
    rep = import_drivers([{"name": "No Key Driver"}], tenant="t", market="PT",
                         fr=fr)
    assert rep.created == 0
    assert "no deterministic key" in rep.quarantined[0].error


# --- re-capture campaign -------------------------------------------------

def test_resolve_method_market_defaults_and_mbway_refusal():
    assert resolve_method("PT") == "stripe"
    assert resolve_method("NG") == "paystack"
    with pytest.raises(RecaptureUnsupported):
        resolve_method("PT", "mbway")


def test_campaign_links_signed_and_idempotent():
    fr = _fr()
    res1 = start_campaign("lisboa_prime", "c1",
                          ["GA-lisboa_prime-Hotel A", "GA-lisboa_prime-Hotel B"],
                          market="PT", secret="site-secret",
                          base_url="https://pay.livery.example",
                          expires_at="2027-01-15", fr=fr)
    assert res1.created == 2 and res1.method == "stripe"
    res2 = start_campaign("lisboa_prime", "c1",
                          ["GA-lisboa_prime-Hotel A", "GA-lisboa_prime-Hotel B"],
                          market="PT", secret="site-secret",
                          base_url="https://pay.livery.example",
                          expires_at="2027-01-15", fr=fr)
    assert res2.created == 0 and res2.existing == 2
    assert res1.links == res2.links  # same signed links, no churn
    for url in res1.links.values():
        token = url.rsplit("/", 1)[1]
        assert len(token) == 64  # HMAC-SHA256 hex


def test_recapture_flow_to_captured_requires_psp_ref():
    fr = _fr()
    secret = "site-secret"
    res = start_campaign("lisboa_prime", "c1", ["Cust A"], market="PT",
                         secret=secret, base_url="https://pay.livery.example",
                         expires_at="2027-01-15", fr=fr)
    token = res.links["Cust A"].rsplit("/", 1)[1]
    assert mark_clicked(token, secret=secret, fr=fr)["status"] == "clicked"
    with pytest.raises(RecaptureError):
        mark_captured("Cust A", campaign="c1", payment_method_ref="", fr=fr)
    out = mark_captured("Cust A", campaign="c1",
                        payment_method_ref="pm_stripe_123", fr=fr)
    assert out["status"] == "captured"
    rep = campaign_report("lisboa_prime", "c1", fr=fr)
    assert rep["captured"] == 1 and rep["rate"] == 1.0 and rep["on_track"]


def test_forged_token_refused_before_state_change():
    fr = _fr()
    res = start_campaign("lisboa_prime", "c1", ["Cust A"], market="PT",
                         secret="site-secret",
                         base_url="https://pay.livery.example",
                         expires_at="2027-01-15", fr=fr)
    forged = sign_token("wrong-secret", campaign="c1", customer="Cust A",
                        expires_at="2027-01-15")
    with pytest.raises(RecaptureError):
        mark_clicked(forged, secret="site-secret", fr=fr)
    assert campaign_report("lisboa_prime", "c1", fr=fr)["clicked"] == 0
    with pytest.raises(RecaptureError):
        mark_clicked("0" * 64, secret="site-secret", fr=fr)


def test_campaign_report_tracks_70pct_target():
    fr = _fr()
    customers = [f"Cust {i}" for i in range(10)]
    start_campaign("lisboa_prime", "c1", customers, market="PT",
                   secret="s", base_url="https://pay.livery.example",
                   expires_at="2027-01-15", fr=fr)
    for c in customers[:6]:
        mark_captured(c, campaign="c1", payment_method_ref=f"pm_{c}", fr=fr)
    rep = campaign_report("lisboa_prime", "c1", fr=fr)
    assert rep["rate"] == 0.6 and rep["on_track"] is False
    assert rep["target"] == RECAPTURE_TARGET
    mark_captured("Cust 6", campaign="c1", payment_method_ref="pm_x", fr=fr)
    assert campaign_report("lisboa_prime", "c1", fr=fr)["on_track"] is True
