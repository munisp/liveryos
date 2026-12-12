"""Fraud gate tests — thresholds, timeout fail-open, shadow never acts."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "apps" / "livery_core"))

from livery_core.funds.fraud_gate import (  # noqa: E402
    FraudDecision,
    FraudGate,
    FraudGateError,
    _threshold_action,
)


def ml_transport(score: float, version: str = "v1", delay: float = 0):
    """Return a fake transport that responds with the given score.
    If delay exceeds timeout, raises a timeout exception."""
    def transport(method, path, payload, headers, timeout):
        if delay > timeout:
            raise TimeoutError(f"delay {delay}s > timeout {timeout}s")
        if delay > 0:
            import time
            time.sleep(min(delay, timeout))
        return 200, {"score": score, "model_version": version}
    return transport


def ml_transport_broken():
    def transport(method, path, payload, headers, timeout):
        raise RuntimeError("connection refused")
    return transport


# ---------------- threshold rules ----------------

def test_threshold_pass_below_07():
    assert _threshold_action(0.0) == "pass"
    assert _threshold_action(0.69) == "pass"
    assert _threshold_action(0.6999) == "pass"


def test_threshold_flag_07_to_09():
    assert _threshold_action(0.7) == "flag"
    assert _threshold_action(0.85) == "flag"
    assert _threshold_action(0.8999) == "flag"


def test_threshold_hold_at_09_and_above():
    assert _threshold_action(0.9) == "hold"
    assert _threshold_action(1.0) == "hold"


# ---------------- gate decisions ----------------

def test_gate_pass_low_score():
    gate = FraudGate(base_url="http://ml", transport=ml_transport(0.3))
    dec = gate.check({"driver_id": "drv-1", "net_minor": 5000})
    assert dec.action == "pass"
    assert dec.score == 0.3
    assert dec.model_version == "v1"
    assert not dec.shadow


def test_gate_flag_mid_score():
    gate = FraudGate(base_url="http://ml", transport=ml_transport(0.75))
    dec = gate.check({"driver_id": "drv-1", "net_minor": 5000})
    assert dec.action == "flag"
    assert dec.score == 0.75


def test_gate_hold_high_score():
    gate = FraudGate(base_url="http://ml", transport=ml_transport(0.95))
    dec = gate.check({"driver_id": "drv-1", "net_minor": 5000})
    assert dec.action == "hold"
    assert dec.score == 0.95


# ---------------- fail-open on ml unavailable ----------------

def test_gate_fail_open_on_transport_error():
    gate = FraudGate(base_url="http://ml", transport=ml_transport_broken())
    dec = gate.check({"driver_id": "drv-1", "net_minor": 5000})
    assert dec.action == "pass"
    assert "ml_unavailable" in dec.reason
    assert not dec.shadow


def test_gate_fail_open_on_no_transport():
    gate = FraudGate(base_url="http://ml", transport=None)
    dec = gate.check({"driver_id": "drv-1", "net_minor": 5000})
    assert dec.action == "pass"
    assert "no transport wired" in dec.reason


def test_gate_fail_open_on_missing_score():
    def bad_transport(method, path, payload, headers, timeout):
        return 200, {"model_version": "v2"}  # missing score
    gate = FraudGate(base_url="http://ml", transport=bad_transport)
    dec = gate.check({"driver_id": "drv-1", "net_minor": 5000})
    assert dec.action == "pass"
    assert "missing score" in dec.reason


# ---------------- timeout ----------------

def test_gate_timeout_fail_open():
    gate = FraudGate(
        base_url="http://ml",
        transport=ml_transport(0.95, delay=0.5),
        timeout_seconds=0.01)
    dec = gate.check({"driver_id": "drv-1", "net_minor": 5000})
    assert dec.action == "pass"
    assert "ml_unavailable" in dec.reason


# ---------------- shadow mode ----------------

def test_shadow_never_acts():
    gate = FraudGate(
        base_url="http://ml",
        transport=ml_transport(0.95),
        shadow=True)
    dec = gate.check({"driver_id": "drv-1", "net_minor": 5000})
    assert dec.action == "pass"
    assert dec.shadow
    assert "would hold" in dec.reason
    assert dec.score == 0.95


def test_shadow_flag_still_passes():
    gate = FraudGate(
        base_url="http://ml",
        transport=ml_transport(0.75),
        shadow=True)
    dec = gate.check({"driver_id": "drv-1", "net_minor": 5000})
    assert dec.action == "pass"
    assert dec.shadow
    assert "would flag" in dec.reason


# ---------------- provenance ----------------

def test_decision_has_audited_at():
    gate = FraudGate(base_url="http://ml", transport=ml_transport(0.5))
    dec = gate.check({"driver_id": "drv-1", "net_minor": 5000})
    assert dec.audited_at is not None


# ---------------- intent integration ----------------

def test_capture_with_fraud_hold_blocks():
    from livery_core.adapters.payments import IntentStore, StripeGateway
    from livery_core.adapters.payments import intent as intent_mod

    def stripe_ok(method, path, payload, headers, timeout):
        return 200, {"id": "pi_123", "status": "succeeded", "currency": "eur"}

    store = IntentStore()
    gw = StripeGateway(secret_key="sk", transport=stripe_ok)
    intent = intent_mod.authorize_intent(
        store, gw, tenant="pt-demo", sales_order="SO-100",
        amount_minor=5000, currency="EUR", customer_ref="cu_1",
        card_token="pm_1", idempotency_key="idem-1")

    with pytest.raises(Exception, match="fraud gate"):
        intent_mod.capture_on_completion(
            store, gw, intent_id=intent.intent_id,
            final_amount_minor=4800, idempotency_key="idem-1",
            fraud_check_fn=lambda ctx: {"action": "hold", "score": 0.95})


def test_capture_with_fraud_flag_allows():
    from livery_core.adapters.payments import IntentStore, StripeGateway
    from livery_core.adapters.payments import intent as intent_mod

    def stripe_ok(method, path, payload, headers, timeout):
        return 200, {"id": "pi_123", "status": "succeeded", "currency": "eur"}

    store = IntentStore()
    gw = StripeGateway(secret_key="sk", transport=stripe_ok)
    intent = intent_mod.authorize_intent(
        store, gw, tenant="pt-demo", sales_order="SO-100",
        amount_minor=5000, currency="EUR", customer_ref="cu_1",
        card_token="pm_1", idempotency_key="idem-1")

    done = intent_mod.capture_on_completion(
        store, gw, intent_id=intent.intent_id,
        final_amount_minor=4800, idempotency_key="idem-1",
        fraud_check_fn=lambda ctx: {"action": "flag", "score": 0.75})
    assert done.state.value == "CAPTURED"


def test_capture_without_fraud_check_works():
    from livery_core.adapters.payments import IntentStore, StripeGateway
    from livery_core.adapters.payments import intent as intent_mod

    def stripe_ok(method, path, payload, headers, timeout):
        return 200, {"id": "pi_123", "status": "succeeded", "currency": "eur"}

    store = IntentStore()
    gw = StripeGateway(secret_key="sk", transport=stripe_ok)
    intent = intent_mod.authorize_intent(
        store, gw, tenant="pt-demo", sales_order="SO-100",
        amount_minor=5000, currency="EUR", customer_ref="cu_1",
        card_token="pm_1", idempotency_key="idem-1")

    done = intent_mod.capture_on_completion(
        store, gw, intent_id=intent.intent_id,
        final_amount_minor=4800, idempotency_key="idem-1")
    assert done.state.value == "CAPTURED"
