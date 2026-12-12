"""MB WAY adapter tests — fake transport only, never the network."""
import hashlib
import hmac
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "apps" / "livery_core"))

from livery_core.adapters.payments.gateway import (  # noqa: E402
    CurrencyFenceError, NotConfiguredError, gateway_for_method)
from livery_core.adapters.payments.mbway import (  # noqa: E402
    MBWayGateway, MBWayPhoneError, MBWayUnsupportedError,
    parse_webhook, validate_pt_mobile, verify_webhook_signature)
from livery_core.adapters.payments.gateway import GatewayError  # noqa: E402


def make_gateway(calls, status=200, body=None):
    def fake_transport(method, url, payload, headers, timeout):
        calls.append((method, url, payload, headers))
        return status, body if body is not None else {
            "id": "mbw_123", "status": "pending_confirmation"}
    return MBWayGateway(merchant_id="m1", api_key="k1",
                        transport=fake_transport)


def test_unconfigured_refuses_loudly():
    g = MBWayGateway(merchant_id=None, api_key=None, transport=None)
    with pytest.raises(NotConfiguredError):
        g.authorize(amount_minor=1500, currency="EUR", reference="r1",
                    customer_ref="+351912345678", idempotency_key="i1")


def test_currency_fence_ngn_refused():
    g = make_gateway([])
    with pytest.raises(CurrencyFenceError):
        g.authorize(amount_minor=1500, currency="NGN", reference="r1",
                    customer_ref="+351912345678", idempotency_key="i1")


def test_authorize_returns_pending_not_paid():
    calls = []
    g = make_gateway(calls)
    res = g.authorize(amount_minor=2450, currency="EUR", reference="ride_9",
                      customer_ref="912345678", idempotency_key="i9")
    assert res.status == "pending_confirmation"
    assert res.gateway == "mbway" and res.currency == "EUR"
    assert res.amount_minor == 2450
    method, url, payload, headers = calls[0]
    assert payload["phone"] == "+351912345678"   # normalized
    assert payload["amount"] == 2450              # integer cents, no float
    assert headers["Idempotency-Key"] == "i9"


def test_capture_maps_terminal_states():
    for native, ok in [("paid", True), ("expired", False),
                       ("declined", False)]:
        g = make_gateway([], body={"id": "mbw_123", "status": native,
                                   "message": native})
        res = g.capture(authorization_ref="mbw_123", amount_minor=2450,
                        idempotency_key="c1")
        assert res.ok is ok and res.status == native


def test_refund_posts_minor_units():
    calls = []
    g = make_gateway(calls, body={"id": "mbw_123", "status": "refund_pending"})
    res = g.refund(capture_ref="mbw_123", amount_minor=1000,
                   idempotency_key="rf1")
    assert calls[0][2]["amount"] == 1000
    assert res.status == "refund_pending"


def test_tokenize_refuses_honestly():
    g = make_gateway([])
    with pytest.raises(MBWayUnsupportedError):
        g.tokenize(card_payload={"number": "4"}, idempotency_key="t1")


def test_phone_validation():
    assert validate_pt_mobile("912 345 678") == "+351912345678"
    assert validate_pt_mobile("+351963456789") == "+351963456789"
    for bad in ["+351812345678", "12345", "+2348012345678", ""]:
        with pytest.raises(MBWayPhoneError):
            validate_pt_mobile(bad)


def test_webhook_signature_verify_before_parse():
    secret = "whsec"
    body = json.dumps({"id": "mbw_123", "status": "paid",
                       "amount": 2450}).encode()
    sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    verify_webhook_signature(body, sig, secret)          # no raise
    with pytest.raises(GatewayError):
        verify_webhook_signature(body, "deadbeef", secret)
    with pytest.raises(GatewayError):
        verify_webhook_signature(body + b"x", sig, secret)


def test_webhook_parse_and_refusals():
    ref, status, amount = parse_webhook(
        {"id": "mbw_123", "status": "paid", "amount": 2450})
    assert (ref, status, amount) == ("mbw_123", "paid", 2450)
    with pytest.raises(GatewayError):
        parse_webhook({"status": "paid"})                # missing id
    with pytest.raises(GatewayError):
        parse_webhook({"id": "x", "status": "paid", "amount": -5})


def test_gateway_for_method_routing():
    g = make_gateway([])
    assert gateway_for_method("EUR", "mbway", mbway=g) is g
    with pytest.raises(CurrencyFenceError):
        gateway_for_method("NGN", "mbway", mbway=g)
    with pytest.raises(NotConfiguredError):
        gateway_for_method("EUR", "mbway", mbway=None)
