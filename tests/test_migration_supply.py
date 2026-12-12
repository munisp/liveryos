"""Phase 80 — supply-side GA migration: affiliate roster → Supplier masters."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_frappe  # noqa: E402
from livery_core.affiliates.engine import (  # noqa: E402
    FarmRequest, Partner, check_eligibility, split_minor,
)
from livery_core.migration.supply import import_affiliates  # noqa: E402


def _fr():
    return fake_frappe.make_frappe()


AFFILIATES = [
    {"company": "Lagos Executive Rides", "code": "LER", "email": "ops@ler.ng",
     "phone": "+2348012345678", "direction": "farm_out", "split_pct": "82.5",
     "currency": "NGN"},
    {"company": "Cascais Premium Cars", "code": "CPC", "direction": "both",
     "split_pct": "80", "currency": "EUR"},
    {"company": "Ad-hoc Partner", "code": "ADH", "direction": "farm_in"},
]


def test_import_affiliates_creates_supplier_masters():
    fr = _fr()
    rep = import_affiliates(AFFILIATES, tenant="lagos_prime", market="NG",
                            batch_id="s1", fr=fr)
    assert rep.ok
    assert rep.created == 3
    docs = fr.get_all("Supplier", filters={})
    assert len(docs) == 3
    ler = [d for d in docs if d.name == "GA-lagos_prime-LER"][0]
    assert ler.supplier_name == "Lagos Executive Rides"
    assert ler.livery_direction == "farm_out"
    assert ler.livery_split_pct == "82.5"
    assert ler.livery_currency == "NGN"
    assert ler.livery_market == "NG"
    assert ler.livery_migration_batch == "s1"
    # Blank split = quote per booking (None), never a guessed default.
    adh = [d for d in docs if d.name == "GA-lagos_prime-ADH"][0]
    assert adh.livery_split_pct is None


def test_import_affiliates_idempotent():
    fr = _fr()
    import_affiliates(AFFILIATES, tenant="lagos_prime", market="NG", fr=fr)
    rep = import_affiliates(AFFILIATES, tenant="lagos_prime", market="NG", fr=fr)
    assert rep.created == 0 and rep.skipped_existing == 3
    assert len(fr.get_all("Supplier", filters={})) == 3


def test_import_affiliates_quarantines_bad_direction():
    fr = _fr()
    rows = [dict(AFFILIATES[0], direction="sometimes")]
    rep = import_affiliates(rows, tenant="lagos_prime", market="NG", fr=fr)
    assert rep.created == 0 and len(rep.quarantined) == 1
    assert "direction" in rep.quarantined[0].error
    assert len(fr.get_all("Supplier", filters={})) == 0


def test_import_affiliates_quarantines_bad_split_never_guesses():
    fr = _fr()
    for bad in ("abc", "0", "120", "-5"):
        rep = import_affiliates([dict(AFFILIATES[0], split_pct=bad)],
                                tenant="lagos_prime", market="NG", fr=fr)
        assert rep.created == 0, bad
        assert len(rep.quarantined) == 1, bad
    assert len(fr.get_all("Supplier", filters={})) == 0


def test_import_affiliates_currency_never_blended():
    fr = _fr()
    rep = import_affiliates([dict(AFFILIATES[0], currency="USD")],
                            tenant="lagos_prime", market="NG", fr=fr)
    assert rep.created == 0 and len(rep.quarantined) == 1
    assert "currency" in rep.quarantined[0].error


def test_import_affiliates_requires_deterministic_key():
    fr = _fr()
    rep = import_affiliates([{"company": "No Code Ltd"}],
                            tenant="lagos_prime", market="NG", fr=fr)
    assert rep.created == 0 and "deterministic key" in rep.quarantined[0].error


def test_migrated_affiliate_flows_through_affiliate_engine():
    """The deterministic name is a working partner_ref: a migrated
    affiliate is farmable with zero re-keying."""
    fr = _fr()
    rep = import_affiliates(AFFILIATES, tenant="lagos_prime", market="NG", fr=fr)
    assert rep.ok
    from decimal import Decimal
    partner = Partner(partner_ref=rep.partners[0], direction="farm_out",
                      split_pct=Decimal("82.5"))
    req = FarmRequest(booking_ref="BK-1", tenant="lagos_prime",
                      service_class="sedan", amount_minor=100000,
                      currency="NGN")
    assert check_eligibility(req, partner).eligible
    theirs, ours = split_minor(req.amount_minor, partner.split_pct)
    assert theirs + ours == 100000
    assert theirs == 82500
