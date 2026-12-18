"""Driver payouts on market rails (SEPA Instant + Verification of Payee, MB WAY, NIBSS NIP) — fake rails, no network."""
import hashlib
import hmac
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "apps" / "livery_core"))

import fake_frappe  # noqa: E402
from livery_core.adapters.payments.hub_payouts import (  # noqa: E402
    HubPayouts, PayoutDestination, iban_valid)
from livery_core.api import instant_payout_api  # noqa: E402
from livery_core.dispatch import driver_payouts  # noqa: E402


def pt_iban(account, bank="0002", branch="0123"):
    """Realistic Portuguese IBAN (NIB check digits included, so it starts PT50)."""
    base = bank + branch + account
    bban = base + f"{98 - int(base) * 100 % 97:02d}"
    n = int("".join(str(int(c, 36)) for c in bban + "PT00"))
    return f"PT{98 - n % 97:02d}{bban}"


GOOD, CLOSE, NOMATCH = pt_iban("12345678923"), pt_iban("12345671111"), pt_iban("12345670000")


class FakeRails:
    """Answers the way the rails service does; records every call."""

    def __init__(self, sct_status="ACSC", nip_code="00"):
        self.calls, self.sct, self.sct_status, self.nip_code, self.polls = [], {}, sct_status, nip_code, 0

    def __call__(self, method, url, payload, headers, timeout):
        path = url.split("/apps/liveryos", 1)[1]
        self.calls.append((method, path, payload, headers))
        if path.startswith("/nibss/"):
            sig = hmac.new(b"nip-secret", json.dumps(payload).encode(), hashlib.sha256).hexdigest()
            assert headers["X-NIP-SIGNATURE"] == sig and headers["INSTITUTION_CODE"] == "999058"
        if path == "/sepa/verification-of-payee":
            tail = payload["iban"][-6:-2]  # the rails service's Portuguese test pattern: account digits before the NIB check
            res = "NMTC" if tail == "0000" else "CMTC" if tail == "1111" else "MTCH"
            return 200, {"result": res, "matched_name": "J. Ferreira" if res == "CMTC" else None}
        if path == "/sepa/instant-credit-transfers":
            if payload["end_to_end_id"] in self.sct:
                return 200, self.sct[payload["end_to_end_id"]]
            body = {"status": self.sct_status, "transaction_id": "SIMTX1", "reason_code": "AM04" if self.sct_status == "RJCT" else None,
                    "reason": "Insufficient funds" if self.sct_status == "RJCT" else None}
            self.sct[payload["end_to_end_id"]] = body
            return 201, body
        if path.startswith("/sepa/instant-credit-transfers/"):
            self.polls += 1
            return 200, {"status": "ACSC" if self.polls >= 2 else "ACSP", "transaction_id": "SIMTX1"}
        if path == "/mbway/transfers":
            ok = not payload["phone"].endswith("0000")
            return 201, {"status": "SUCCESS" if ok else "REJECTED", "transaction_id": "MBW1",
                         "reason": None if ok else "This phone number is not registered with MB WAY"}
        if path == "/nibss/nameenquiry":
            return 200, {"responseCode": "00", "accountName": "TUNDE BAKARE", "sessionID": "NE1"}
        if path == "/nibss/fundstransfer":
            return 200, {"responseCode": self.nip_code, "sessionID": "S1"}
        if path == "/nibss/tsq":
            return 200, {"responseCode": "00"}
        raise AssertionError(path)


def rails(fake):
    return HubPayouts(base_url="http://hub/apps/liveryos", sepa_key="sk", mbway_key="mk", nip_secret="nip-secret",
                      nip_institution="999058", transport=fake, sleep=lambda s: None)


def dest(**kw):
    return PayoutDestination(**{"account_name": "João Ferreira", **kw})


def test_iban_checksum():
    assert GOOD.startswith("PT50") and len(GOOD) == 25
    assert iban_valid(GOOD) and not iban_valid(GOOD[:-1] + "9") and not iban_valid("PT50" + "1" * 10)


def test_sepa_instant_needs_an_exact_payee_match():
    f = FakeRails()
    r = rails(f).pay(payout_id="ipreq_1", dest=dest(rail="SEPA Instant", iban=GOOD), amount_minor=4550, currency="EUR")
    assert r["paid"] and r["status"] == "ACSC" and r["payee_check"] == "MTCH"
    sent = [c for c in f.calls if c[1] == "/sepa/instant-credit-transfers"][0][2]
    assert sent["end_to_end_id"] == "ipreq_1" and sent["amount"] == 4550 and sent["creditor"]["iban"] == GOOD
    for iban, result in ((CLOSE, "CMTC"), (NOMATCH, "NMTC")):
        f = FakeRails()
        r = rails(f).pay(payout_id="ipreq_2", dest=dest(rail="SEPA Instant", iban=iban), amount_minor=1, currency="EUR")
        assert not r["paid"] and r["payee_check"] == result
        assert not any(c[1] == "/sepa/instant-credit-transfers" for c in f.calls)  # no money moves without a match
    assert "J. Ferreira" in rails(FakeRails()).check_payee(dest(rail="SEPA Instant", iban=CLOSE))["message"]


def test_sepa_rejection_and_in_progress():
    r = rails(FakeRails(sct_status="RJCT")).pay(payout_id="p", dest=dest(rail="SEPA Instant", iban=GOOD), amount_minor=1, currency="EUR")
    assert not r["paid"] and "AM04" in r["reason"]
    f = FakeRails(sct_status="ACSP")
    r = rails(f).pay(payout_id="p", dest=dest(rail="SEPA Instant", iban=GOOD), amount_minor=1, currency="EUR")
    assert r["paid"] and f.polls == 2  # polled until settled


def test_mbway_and_currency_fence():
    assert rails(FakeRails()).pay(payout_id="p", dest=dest(rail="MB WAY", mbway_phone="+351 912 400 101"), amount_minor=2000, currency="EUR")["paid"]
    r = rails(FakeRails()).pay(payout_id="p", dest=dest(rail="MB WAY", mbway_phone="+351 912 400 000"), amount_minor=1, currency="EUR")
    assert not r["paid"] and "not registered" in r["reason"]
    r = rails(FakeRails()).pay(payout_id="p", dest=dest(rail="SEPA Instant", iban=GOOD), amount_minor=1, currency="NGN")
    assert not r["paid"] and "EUR" in r["reason"]


def test_nip_pays_only_when_the_bank_name_matches():
    f = FakeRails()
    r = rails(f).pay(payout_id="p", dest=dest(rail="NIBSS NIP", bank_code="058", account_number="0123456789"), amount_minor=1, currency="NGN")
    assert not r["paid"] and r["payee_check"] == "NAME_MISMATCH" and "TUNDE BAKARE" in r["reason"]
    assert not any(c[1] == "/nibss/fundstransfer" for c in f.calls)


def test_nip_name_enquiry_then_transfer():
    f = FakeRails()
    r = rails(f).pay(payout_id="p", dest=dest(rail="NIBSS NIP", bank_code="058", account_number="0123456789", account_name="Tunde Bakare"),
                     amount_minor=3150000, currency="NGN")
    assert r["paid"] and r["bank_name"] == "TUNDE BAKARE"
    ft = [c for c in f.calls if c[1] == "/nibss/fundstransfer"][0][2]
    assert ft["nameEnquiryRef"] == "NE1" and ft["amountKobo"] == 3150000 and ft["paymentReference"] == "p"
    assert rails(FakeRails(nip_code="09")).pay(payout_id="p", dest=dest(rail="NIBSS NIP", bank_code="058", account_number="0123456789",
                                                                       account_name="BAKARE TUNDE"),
                                               amount_minor=1, currency="NGN")["paid"]  # settled by TSQ
    assert not rails(FakeRails(nip_code="51")).pay(payout_id="p", dest=dest(rail="NIBSS NIP", bank_code="058", account_number="0123456789",
                                                                           account_name="Tunde Bakare"),
                                                   amount_minor=1, currency="NGN")["paid"]


def test_unconfigured_is_none():
    assert HubPayouts.from_env({}) is None


def _setup(rail_fields):
    fr = fake_frappe.make_frappe()
    fr.get_doc({"doctype": "Driver", "name": "drv-1", "full_name": "João Ferreira", **rail_fields}).insert(ignore_permissions=True)
    ride = fr.get_doc({"doctype": "Livery Ride", "name": "R-1", "driver": "drv-1", "currency": "EUR", "status": "QUOTED",
                       "settlement_status": "", "driver_earning_minor": 0})
    ride.insert(ignore_permissions=True)
    for st in ["ASSIGNED", "EN_ROUTE", "AT_PICKUP", "IN_PROGRESS", "COMPLETED"]:
        ride.status = st
        ride.save(ignore_permissions=True)
    ride.settlement_status, ride.driver_earning_minor = "SETTLED", 20000
    ride.save(ignore_permissions=True)
    r = instant_payout_api.request("lisboa_prime", "drv-1", "EUR", 5000, fee_flat_minor=0, fee_pct_bps=0, per_day_cap_minor=50000,
                                   per_amount_cap_minor=20000, min_balance_minor=0, fr=fr)
    return fr, r["payout_id"]


def test_api_pays_on_the_drivers_rail():
    fr, pid = _setup({"livery_payout_rail": "SEPA Instant", "livery_payout_account_name": "João Ferreira", "livery_payout_iban": GOOD})
    out = instant_payout_api.process_with_rails(pid, rails=rails(FakeRails()), fr=fr)
    assert out["status"] == "PAID" and out["rail"]["status"] == "ACSC"
    assert fr.get_doc("Livery Instant Payout", pid).status == "PAID"


def test_api_no_match_fails_and_waits_when_unconfigured():
    fr, pid = _setup({"livery_payout_rail": "SEPA Instant", "livery_payout_account_name": "João Ferreira", "livery_payout_iban": NOMATCH})
    out = instant_payout_api.process_with_rails(pid, rails=rails(FakeRails()), fr=fr)
    assert out["status"] == "FAILED" and out["rail"]["payee_check"] == "NMTC"
    fr2, pid2 = _setup({})
    import os
    saved = os.environ.pop("LIVERY_PAYOUT_RAILS_URL", None)
    try:
        assert instant_payout_api.process_with_rails(pid2, fr=fr2)["status"] == "REQUESTED"
    finally:
        if saved is not None:
            os.environ["LIVERY_PAYOUT_RAILS_URL"] = saved
    assert fr2.get_doc("Livery Instant Payout", pid2).status == "REQUESTED"
    assert instant_payout_api.process_requested(rails=rails(FakeRails()), fr=fr2)[0]["status"] == "FAILED"  # no payout method set


def test_driver_validate_records_the_bank_check():
    class Doc:
        livery_payout_rail, livery_payout_account_name, livery_payout_iban, livery_payout_check = "SEPA Instant", "João Ferreira", CLOSE, ""
    d = Doc()
    driver_payouts.validate(d, rails=rails(FakeRails()))
    assert "J. Ferreira" in d.livery_payout_check
