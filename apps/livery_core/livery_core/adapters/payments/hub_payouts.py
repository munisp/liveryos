"""Driver payouts on each market's own rails, through a payment-rails service (dev: the NewWave Integration Hub).

Portugal (EUR):
  - SEPA Instant credit transfer to the driver's IBAN. Verification of Payee runs first (required for euro credit
    transfers under Regulation (EU) 2024/886): only an exact match (MTCH) is paid; a close match (CMTC) returns the
    bank's version of the name so operations can correct the driver record; no match (NMTC) is never paid.
  - MB WAY transfer to the driver's Portuguese mobile number.
Nigeria (NGN):
  - NIBSS NIP: name enquiry, then funds transfer to the NUBAN; an in-progress answer (09) is settled by a status query.

The payout id is the end-to-end / payment reference, so a repeated attempt can never pay twice: the rail answers a
repeat with the first result. Amounts are integer minor units (cents, kobo).

Honesty rules (same as the gateways): nothing configured -> NotConfiguredError, never a pretend payout; an unclear
result is reported as unclear (paid False with the rail status), never as paid.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

from .gateway import GatewayError, NotConfiguredError
from .mbway import validate_pt_mobile

Transport = Callable[[str, str, dict, dict, float], "tuple[int, dict]"]

RAIL_SEPA, RAIL_MBWAY, RAIL_NIP = "SEPA Instant", "MB WAY", "NIBSS NIP"
RAIL_CURRENCY = {RAIL_SEPA: "EUR", RAIL_MBWAY: "EUR", RAIL_NIP: "NGN"}


@dataclass(frozen=True)
class PayoutDestination:
    rail: str = ""
    account_name: str = ""
    iban: str = ""
    mbway_phone: str = ""
    bank_code: str = ""
    account_number: str = ""

    @classmethod
    def from_driver(cls, doc) -> "PayoutDestination":
        g = (doc.get if hasattr(doc, "get") else lambda k, d=None: getattr(doc, k, d))
        return cls(rail=(g("livery_payout_rail") or "").strip(),
                   account_name=" ".join(str(g("livery_payout_account_name") or g("full_name") or "").split()),
                   iban=re.sub(r"\s+", "", str(g("livery_payout_iban") or "")).upper(),
                   mbway_phone=str(g("livery_payout_mbway_phone") or "").strip(),
                   bank_code=str(g("livery_payout_bank_code") or "").strip(),
                   account_number=re.sub(r"\D", "", str(g("livery_payout_account_number") or "")))


def _same_name(a: str, b: str) -> bool:
    """Bank names come upper-case and unaccented; compare words, order-insensitive."""
    import unicodedata  # noqa: PLC0415
    norm = lambda x: sorted(unicodedata.normalize("NFKD", x or "").encode("ascii", "ignore").decode().upper().replace(",", " ").split())
    return bool(norm(a)) and norm(a) == norm(b)


def iban_valid(iban: str) -> bool:
    s = re.sub(r"\s+", "", iban or "").upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", s) or (s.startswith("PT") and len(s) != 25):
        return False
    return int("".join(str(int(ch, 36)) for ch in s[4:] + s[:4])) % 97 == 1


def _urllib_transport(method: str, url: str, payload: dict, headers: dict, timeout: float) -> "tuple[int, dict]":
    data = None if method == "GET" else json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 — URL comes from operator config
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


class HubPayouts:
    """One client for the three rails. base_url is the app's root on the rails service, e.g.
    http://hub-connect.integrationhub.svc.cluster.local:8090/apps/liveryos (rails at /sepa, /mbway, /nibss)."""

    def __init__(self, *, base_url: str, sepa_key: str = "", mbway_key: str = "", nip_secret: str = "",
                 nip_institution: str = "", transport: Optional[Transport] = None,
                 sleep: Callable[[float], None] = time.sleep, poll_seconds: float = 15.0, timeout: float = 20.0):
        if not base_url:
            raise NotConfiguredError("payout rails service URL is not configured")
        self.base = base_url.rstrip("/")
        self.keys = dict(sepa=sepa_key, mbway=mbway_key)
        self.nip_secret, self.nip_institution = nip_secret, nip_institution
        self._t = transport or _urllib_transport
        self._sleep, self._poll, self._timeout = sleep, poll_seconds, timeout

    @classmethod
    def from_env(cls, env=None, **kw) -> "Optional[HubPayouts]":
        env = os.environ if env is None else env
        if not env.get("LIVERY_PAYOUT_RAILS_URL"):
            return None
        return cls(base_url=env["LIVERY_PAYOUT_RAILS_URL"], sepa_key=env.get("LIVERY_PAYOUT_SEPA_KEY", ""),
                   mbway_key=env.get("LIVERY_PAYOUT_MBWAY_KEY", ""), nip_secret=env.get("LIVERY_PAYOUT_NIP_SECRET", ""),
                   nip_institution=env.get("LIVERY_PAYOUT_NIP_INSTITUTION", ""), **kw)

    # ── transport helpers ──────────────────────────────────────────────────
    def _bearer(self, rail: str, method: str, path: str, payload: dict) -> "tuple[int, dict]":
        if not self.keys.get(rail):
            raise NotConfiguredError(f"{rail} key is not configured")
        return self._t(method, f"{self.base}/{rail}{path}", payload, {"Authorization": "Bearer " + self.keys[rail]}, self._timeout)

    def _nip(self, path: str, payload: dict) -> "tuple[int, dict]":
        if not (self.nip_secret and self.nip_institution):
            raise NotConfiguredError("NIBSS NIP credentials are not configured")
        raw = json.dumps(payload)
        sig = hmac.new(self.nip_secret.encode(), raw.encode(), hashlib.sha256).hexdigest()
        # The signature covers the exact bytes sent, so hand the transport the same serialisation.
        return self._t("POST", f"{self.base}/nibss{path}", json.loads(raw),
                       {"X-NIP-SIGNATURE": sig, "INSTITUTION_CODE": self.nip_institution, "X-NIP-TIMESTAMP": str(int(time.time() * 1000))},
                       self._timeout)

    # ── payee checks ───────────────────────────────────────────────────────
    def check_payee(self, dest: PayoutDestination) -> dict:
        """Name check before money moves. Returns {ok, result, message, bank_name?}."""
        if dest.rail == RAIL_SEPA:
            if not iban_valid(dest.iban):
                return dict(ok=False, result="INVALID", message="The IBAN is not valid (checksum or length).")
            status, body = self._bearer("sepa", "POST", "/verification-of-payee", dict(iban=dest.iban, name=dest.account_name))
            if status != 200:
                return dict(ok=False, result="ERROR", message=f"Verification of Payee failed ({status}): {body.get('message', '')}")
            res = body.get("result")
            msg = {"MTCH": "Name matches the account holder (Verification of Payee).",
                   "CMTC": f"Close match: the bank has the account holder as {body.get('matched_name')}. Correct the payout name.",
                   "NMTC": "Name does not match the account holder. Check the IBAN and name."}.get(res, f"Verification not possible ({res}).")
            return dict(ok=res == "MTCH", result=res, message=msg, bank_name=body.get("matched_name"))
        if dest.rail == RAIL_MBWAY:
            try:
                validate_pt_mobile(dest.mbway_phone)
            except GatewayError as e:
                return dict(ok=False, result="INVALID", message=str(e))
            return dict(ok=True, result="FORMAT_OK", message="Portuguese mobile number; MB WAY confirms the wallet when paying.")
        if dest.rail == RAIL_NIP:
            if not (re.fullmatch(r"\d{10}", dest.account_number) and dest.bank_code):
                return dict(ok=False, result="INVALID", message="A 10-digit NUBAN and a bank code are needed.")
            status, body = self._nip("/nameenquiry", dict(destinationBankCode=dest.bank_code, destinationAccountNum=dest.account_number,
                                                          channelCode=1, nameEnquiryRef="NE" + str(int(time.time() * 1000))))
            if status == 200 and body.get("responseCode") == "00":
                bank_name = body.get("accountName") or ""
                if not _same_name(bank_name, dest.account_name):
                    # Money only goes to the person on the account: the payout name must be the bank's name.
                    return dict(ok=False, result="NAME_MISMATCH", bank_name=bank_name,
                                message=f"The bank has this account as {bank_name}, not {dest.account_name or 'the payout name'}. "
                                        "Check the account with the driver; payouts wait until the names match.")
                return dict(ok=True, result="00", message=f"Bank account name: {bank_name} (matches)", bank_name=bank_name,
                            session=body.get("sessionID"))
            return dict(ok=False, result=body.get("responseCode", str(status)), message="The bank could not find this account.")
        return dict(ok=False, result="NO_RAIL", message="No payout method set for this driver.")

    # ── payouts ────────────────────────────────────────────────────────────
    def pay(self, *, payout_id: str, dest: PayoutDestination, amount_minor: int, currency: str, narration: str = "") -> dict:
        currency = (currency or "").upper()
        base = dict(paid=False, rail=dest.rail or None, reference=payout_id)
        if not dest.rail:
            return dict(base, reason="No payout method set for this driver.")
        if RAIL_CURRENCY.get(dest.rail) != currency:
            return dict(base, reason=f"{dest.rail} pays {RAIL_CURRENCY.get(dest.rail)}, this payout is in {currency}.")
        narration = narration or f"LiveryOS driver pay {payout_id}"
        if dest.rail == RAIL_SEPA:
            check = self.check_payee(dest)
            if not check["ok"]:
                return dict(base, reason=check["message"], payee_check=check["result"])
            status, body = self._bearer("sepa", "POST", "/instant-credit-transfers", dict(
                end_to_end_id=payout_id, amount=int(amount_minor), currency="EUR",
                creditor=dict(name=dest.account_name, iban=dest.iban), remittance_information=narration[:140]))
            if status not in (200, 201):
                return dict(base, reason=f"Transfer refused ({status}): {body.get('message', '')}")
            waited = 0.0
            while body.get("status") == "ACSP" and waited < self._poll:  # SCT Inst is final within seconds
                self._sleep(1.0); waited += 1.0
                status, body = self._bearer("sepa", "GET", f"/instant-credit-transfers/{payout_id}", {})
            st = body.get("status")
            return dict(base, paid=st == "ACSC", status=st, payee_check="MTCH", provider_reference=body.get("transaction_id"),
                        reason=None if st == "ACSC" else (f"Rejected {body.get('reason_code')}: {body.get('reason')}" if st == "RJCT"
                                                          else "Still in progress at the bank; check again before paying any other way."))
        if dest.rail == RAIL_MBWAY:
            phone = validate_pt_mobile(dest.mbway_phone)
            status, body = self._bearer("mbway", "POST", "/transfers", dict(reference=payout_id, phone=phone, amount=int(amount_minor),
                                                                            name=dest.account_name))
            st = body.get("status")
            return dict(base, paid=st == "SUCCESS", status=st or str(status), provider_reference=body.get("transaction_id"),
                        reason=None if st == "SUCCESS" else (body.get("reason") or body.get("message") or f"MB WAY answered {status}"))
        # NIBSS NIP
        check = self.check_payee(dest)
        if not check["ok"]:
            return dict(base, reason=check["message"], payee_check=check["result"])
        status, body = self._nip("/fundstransfer", dict(
            paymentReference=payout_id, nameEnquiryRef=check.get("session"), destinationBankCode=dest.bank_code,
            destinationAccountNum=dest.account_number, beneficiaryAccountName=check.get("bank_name"),
            amountKobo=int(amount_minor), narration=narration[:100]))
        code, waited = body.get("responseCode"), 0.0
        while code == "09" and waited < self._poll:
            self._sleep(1.0); waited += 1.0
            _, tsq = self._nip("/tsq", dict(sessionID=body.get("sessionID")))
            code = tsq.get("responseCode")
        return dict(base, paid=code == "00", status=code, provider_reference=body.get("sessionID"), bank_name=check.get("bank_name"),
                    reason=None if code == "00" else ("Still in progress at NIBSS; query again before paying any other way." if code == "09"
                                                      else f"NIP response {code}: {body.get('message', '')}"))
