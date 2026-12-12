"""MB WAY adapter — Portugal's mobile wallet (SIBS), EUR only.

MB WAY is how Portuguese riders actually pay: the merchant creates a
payment request against the customer's PT mobile number, the customer
approves it in the MB WAY app, and the provider confirms via webhook
(or a status poll as fallback). Typical integration is through the SIBS
API Marketplace or a licensed PSP (ifthenpay / easypay / EuPago-class);
this adapter speaks that shape with an injectable transport and base URL
so any of those providers can be wired without touching the domain layer.

Honesty rules (same as the other gateways):
- EUR ONLY — anything else raises CurrencyFenceError, never a conversion.
- `authorize` returns status "pending_confirmation" — the money is NOT
  moved until the customer approves in-app; nothing here pretends a
  created request is a completed payment.
- `capture` is a status confirmation (the MB WAY flow has no separate
  capture step): pending → paid | expired | declined, provider-native
  strings preserved in `status`.
- No card tokenization exists in MB WAY — tokenize() refuses honestly.
- No credentials / no transport → NotConfiguredError, never a fake charge.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Optional

from .gateway import (
    CurrencyFenceError,
    GatewayError,
    GatewayResult,
    NotConfiguredError,
    Transport,
    _check_currency,
)

# PT mobile numbers: +351 9X XXX XXXX (9 followed by 1/2/3/6).
_PT_MOBILE = re.compile(r"^(\+351)?9[1236]\d{7}$")

# Terminal states we treat as failed confirmations.
_FAILED_STATES = {"expired", "declined", "cancelled", "canceled", "failed"}


class MBWayPhoneError(GatewayError):
    """Not a Portuguese mobile number — MB WAY cannot reach it."""


class MBWayUnsupportedError(GatewayError):
    """Operation does not exist in the MB WAY model."""


def validate_pt_mobile(phone: str) -> str:
    """Normalize to +3519XXXXXXXX or raise. MB WAY only reaches PT mobiles."""
    digits = re.sub(r"[\s\-]", "", phone or "")
    if _PT_MOBILE.match(digits):
        return digits if digits.startswith("+351") else f"+351{digits}"
    raise MBWayPhoneError(
        f"{phone!r} is not a Portuguese mobile (+351 9X XXX XXXX); "
        "MB WAY payments require one."
    )


class MBWayGateway:
    """MB WAY via SIBS/PSP wire shape. `transport` is injectable for tests."""

    name = "mbway"
    currencies = frozenset({"EUR"})
    DEFAULT_BASE = "https://api.ifthenpay.com/mbway"  # PSP-class default

    def __init__(self, *, merchant_id: Optional[str],
                 api_key: Optional[str],
                 base_url: Optional[str] = None,
                 transport: Optional[Transport] = None,
                 timeout_seconds: float = 20.0):
        self._merchant = merchant_id
        self._key = api_key
        self._base = (base_url or self.DEFAULT_BASE).rstrip("/")
        self._transport = transport
        self._timeout = timeout_seconds

    # -- internals ---------------------------------------------------------

    def _call(self, method: str, path: str, payload: dict,
              idempotency_key: str) -> "tuple[int, dict]":
        if not self._merchant or not self._key or self._transport is None:
            raise NotConfiguredError(
                "MBWayGateway has no merchant_id/api_key/transport — "
                "refusing to fake a payment request."
            )
        headers = {
            "Authorization": f"Bearer {self._key}",
            "X-Merchant-Id": self._merchant,
            "Idempotency-Key": idempotency_key,
        }
        return self._transport(method, f"{self._base}{path}", payload,
                               headers, self._timeout)

    def _result(self, status: int, body: dict, *, amount_minor: int,
                fallback_status: str) -> GatewayResult:
        if not isinstance(body, dict):
            raise GatewayError(f"mbway: non-object response (HTTP {status})")
        native = str(body.get("status") or fallback_status)
        ref = str(body.get("id") or body.get("requestId") or "")
        ok = 200 <= status < 300 and native not in _FAILED_STATES
        reason = None if ok else str(body.get("message") or native)
        return GatewayResult(
            ok=ok, reference=ref, amount_minor=amount_minor,
            currency="EUR", status=native, gateway=self.name,
            raw_status_code=status, failure_reason=reason)

    # -- protocol ----------------------------------------------------------

    def authorize(self, *, amount_minor: int, currency: str, reference: str,
                  customer_ref: str, card_token: str = "",
                  idempotency_key: str) -> GatewayResult:
        """Create the MB WAY payment request. `customer_ref` is the rider's
        PT mobile. Returns status "pending_confirmation" — approval happens
        in the rider's MB WAY app, not here."""
        cur = _check_currency(self.name, self.currencies, currency)
        phone = validate_pt_mobile(customer_ref)
        status, body = self._call("POST", "/payments", {
            "merchantId": self._merchant,
            "amount": amount_minor,          # integer cents — no floats
            "currency": cur,
            "phone": phone,
            "reference": reference,
            "description": f"LiveryOS ride {reference}",
        }, idempotency_key)
        return self._result(status, body, amount_minor=amount_minor,
                            fallback_status="pending_confirmation")

    def capture(self, *, authorization_ref: str, amount_minor: int,
                idempotency_key: str) -> GatewayResult:
        """Confirm the outcome of a pending request (poll fallback for the
        confirmation webhook). MB WAY has no separate capture step — this
        maps paid | expired | declined honestly."""
        status, body = self._call(
            "GET", f"/payments/{authorization_ref}", {}, idempotency_key)
        return self._result(status, body, amount_minor=amount_minor,
                            fallback_status="unknown")

    def refund(self, *, capture_ref: str, amount_minor: int,
               idempotency_key: str) -> GatewayResult:
        status, body = self._call("POST", f"/payments/{capture_ref}/refund",
                                  {"amount": amount_minor}, idempotency_key)
        return self._result(status, body, amount_minor=amount_minor,
                            fallback_status="refund_pending")

    def tokenize(self, *, card_payload: dict,
                 idempotency_key: str) -> GatewayResult:
        raise MBWayUnsupportedError(
            "MB WAY has no card tokenization — the wallet is keyed by "
            "phone number. Use authorize() with the rider's PT mobile."
        )


# -- confirmation webhook ---------------------------------------------------

def verify_webhook_signature(raw_body: bytes, signature_header: str,
                             webhook_secret: str) -> None:
    """HMAC-SHA256 over the raw body, hex digest, constant-time compare.
    Verified BEFORE any parsing — an unverified callback is rejected."""
    expected = hmac.new(webhook_secret.encode(), raw_body,
                        hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature_header or ""):
        raise GatewayError("mbway webhook: signature mismatch — rejected")


def parse_webhook(payload: dict) -> "tuple[str, str, int]":
    """(reference, native_status, amount_minor) from a confirmation callback.
    Unknown shapes raise — we never guess at money movement."""
    try:
        ref = str(payload["id"])
        status = str(payload["status"])
        amount = int(payload["amount"])
    except (KeyError, TypeError, ValueError) as exc:
        raise GatewayError(f"mbway webhook: unparseable payload ({exc})")
    if amount < 0:
        raise GatewayError("mbway webhook: negative amount refused")
    return ref, status, amount
