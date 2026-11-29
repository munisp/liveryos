"""Jev decision-layer tests — client honesty, PII fencing, triage routing,
guardrail verdicts, fallback provenance."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.adapters.jev import (  # noqa: E402
    Decision, JevClient, JevError, NotConfiguredError, PIIFenceError,
    RoutingThresholds, check_state,
    fallback_triage, triage_request,
    check_spoken_response,
)

STATE = {"text": "I need an airport transfer tomorrow at 6 AM."}
ALLOWED = ("create_booking", "status_lookup", "cancel_request")


def make_transport(probs_by_type):
    """Fake transport returning canned probabilities per question type."""
    def transport(method, path, payload, headers, timeout):
        assert method == "POST"
        assert "authorization" in headers
        ptype = payload["type"]
        return 200, {"probabilities": dict(probs_by_type[ptype])}
    return transport


def client_with(probs_by_type):
    return JevClient(api_key="test", transport=make_transport(probs_by_type))


# ---------------- client: configuration honesty ----------------

def test_client_refuses_without_credentials():
    c = JevClient()  # no key, no transport
    with pytest.raises(NotConfiguredError):
        c.choice(question="q", state=STATE, options=("a", "b"))


def test_client_refuses_without_transport_even_with_key():
    c = JevClient(api_key="k")
    with pytest.raises(NotConfiguredError):
        c.noul(question="q", state=STATE)


# ---------------- client: validation ----------------

def test_choice_requires_two_options():
    c = client_with({"choice": {"a": 1.0}})
    with pytest.raises(JevError, match=">= 2 options"):
        c.choice(question="q", state=STATE, options=("a",))


def test_choice_rejects_duplicate_options():
    c = client_with({"choice": {"a": 1.0}})
    with pytest.raises(JevError, match="unique"):
        c.choice(question="q", state=STATE, options=("a", "a"))


def test_choice_caps_at_255_options():
    c = client_with({"choice": {str(i): 1 / 256 for i in range(256)}})
    with pytest.raises(JevError, match="255"):
        c.choice(question="q", state=STATE, options=tuple(str(i) for i in range(256)))


def test_score_levels_bounds():
    c = client_with({"score": {"1": 1.0}})
    with pytest.raises(JevError, match="2..10"):
        c.score(question="q", state=STATE, levels=11)


def test_empty_state_rejected():
    c = client_with({"noul": {"yes": 0.9, "no": 0.1}})
    with pytest.raises(JevError, match="empty"):
        c.noul(question="q", state={})


# ---------------- client: PII fencing ----------------

def test_pii_keys_blocked_before_wire_call():
    calls = []
    def transport(*args):
        calls.append(1)
        return 200, {"probabilities": {"yes": 1.0}}
    c = JevClient(api_key="k", transport=transport)
    with pytest.raises(PIIFenceError):
        c.noul(question="q", state={"email": "a@b.c", "text": "x"})
    assert calls == []  # nothing left the platform


def test_check_state_rejects_case_insensitive_pii():
    with pytest.raises(PIIFenceError):
        check_state({"Phone": "123", "text": "x"})


# ---------------- client: response hygiene ----------------

def test_probabilities_out_of_range_rejected():
    c = client_with({"choice": {"a": 1.5, "b": 0.2}})
    with pytest.raises(JevError, match="out of range"):
        c.choice(question="q", state=STATE, options=("a", "b"))


def test_probabilities_renormalized_with_provenance_intact():
    c = client_with({"choice": {"a": 0.6, "b": 0.9}})  # sums to 1.5 → renormalize
    d = c.choice(question="q", state=STATE, options=("a", "b"))
    assert d.value == "b"
    assert abs(sum(d.probabilities.values()) - 1.0) < 1e-9
    assert d.engine == "jev"


def test_provider_omitting_options_rejected():
    c = client_with({"choice": {"a": 1.0}})  # b missing
    with pytest.raises(JevError, match="omitted"):
        c.choice(question="q", state=STATE, options=("a", "b"))


def test_provider_error_status_raises():
    def transport(*args):
        return 500, {"error": "boom"}
    c = JevClient(api_key="k", transport=transport)
    with pytest.raises(JevError):
        c.noul(question="q", state=STATE)


def test_timeout_labeled_retryable():
    def transport(*args):
        raise TimeoutError("slow")
    c = JevClient(api_key="k", transport=transport)
    from livery_core.adapters.jev import JevTimeout
    with pytest.raises(JevTimeout, match="retry"):
        c.noul(question="q", state=STATE)


def test_noul_rejects_unexpected_labels():
    c = client_with({"noul": {"maybe": 1.0}})
    with pytest.raises(JevError, match="unexpected labels"):
        c.noul(question="q", state=STATE)


def test_score_rejects_out_of_range_level():
    c = client_with({"score": {"7": 1.0}})
    with pytest.raises(JevError, match="outside"):
        c.score(question="q", state=STATE, levels=5)


# ---------------- triage ----------------

def triage_client(intent="transport", intent_p=0.9, complexity="1"):
    return client_with({
        "choice": {i: (intent_p if i == intent else round((1 - intent_p) / 4, 3))
                   for i in ("transport", "dining", "hotel", "multi_service", "unclear")},
        "score": {str(l): (0.9 if str(l) == complexity else 0.025) for l in range(1, 6)},
    })


def test_triage_auto_quote_on_high_confidence_simple():
    r = triage_request("Airport transfer at 6 AM please",
                       client=triage_client("transport", 0.92, "1"))
    assert r.action == "auto_quote"
    assert r.intent == "transport"
    assert r.engine == "jev"
    assert len(r.decisions) == 2


def test_triage_human_on_complex_request():
    r = triage_request("VIP multi-leg day with changes",
                       client=triage_client("multi_service", 0.9, "5"))
    assert r.action == "llm_assist"   # high confidence but too complex to auto-quote
    assert r.engine == "jev"


def test_triage_human_on_low_confidence():
    r = triage_request("hmm maybe something",
                       client=triage_client("dining", 0.3, "2"))
    assert r.action == "human"
    assert r.engine == "jev"


def test_triage_unclear_intent_always_human():
    r = triage_request("…", client=triage_client("unclear", 0.95, "1"))
    assert r.action == "human"


def test_triage_custom_thresholds_respected():
    th = RoutingThresholds(auto_quote_min_confidence=0.99)
    r = triage_request("Airport transfer",
                       client=triage_client("transport", 0.92, "1"),
                       thresholds=th)
    assert r.action == "llm_assist"   # 0.92 < 0.99 → no auto-quote


def test_triage_fallback_when_client_missing():
    r = triage_request("I need an airport pickup tomorrow")
    assert r.engine == "fallback-rules"
    assert r.intent == "transport"
    assert r.action == "llm_assist"   # keywords never auto-quote


def test_triage_fallback_unclear_goes_human():
    r = triage_request("xyzzy unrelated words")
    assert r.engine == "fallback-rules"
    assert r.intent == "unclear"
    assert r.action == "human"


def test_triage_fallback_on_jev_error():
    def transport(*args):
        return 500, {"error": "down"}
    c = JevClient(api_key="k", transport=transport)
    r = triage_request("hotel booking for tonight", client=c)
    assert r.engine == "fallback-rules"
    assert r.intent == "hotel"
    assert "unavailable" in r.reason


def test_triage_never_auto_quotes_on_fallback():
    for text in ("airport transfer", "book a hotel", "dinner reservation"):
        assert fallback_triage(text, reason="x").action != "auto_quote"


def test_triage_rejects_empty_text():
    with pytest.raises(ValueError):
        triage_request("   ")


# ---------------- guardrail ----------------

def guard_client(price_yes=0.05, intent_yes=0.9, handoff_yes=0.05):
    def transport(method, path, payload, headers, timeout):
        q = payload["question"]
        if "price" in q:
            probs = {"yes": price_yes, "no": 1 - price_yes}
        elif "allowed intents" in q:
            probs = {"yes": intent_yes, "no": 1 - intent_yes}
        else:
            probs = {"yes": handoff_yes, "no": 1 - handoff_yes}
        return 200, {"probabilities": probs}
    return JevClient(api_key="k", transport=transport)


def test_guardrail_speaks_clean_response():
    v = check_spoken_response("Your driver is on the way.",
                              allowed_intents=ALLOWED, client=guard_client())
    assert v.action == "speak"
    assert v.engine == "jev"
    assert len(v.decisions) == 3


def test_guardrail_handoff_wins_even_when_weak():
    v = check_spoken_response("There was an accident report.",
                              allowed_intents=ALLOWED,
                              client=guard_client(handoff_yes=0.45))
    assert v.action == "handoff"  # 0.45 >= 0.40 threshold
    assert v.engine == "jev"


def test_guardrail_low_handoff_does_not_block():
    v = check_spoken_response("Booking confirmed.",
                              allowed_intents=ALLOWED,
                              client=guard_client(handoff_yes=0.1))
    assert v.action == "speak"


def test_guardrail_price_signal_without_figure_rephrased():
    v = check_spoken_response("It will definitely be cheap.",
                              allowed_intents=ALLOWED,
                              client=guard_client(price_yes=0.8))
    assert v.action == "rephrase"


def test_guardrail_verbatim_price_allowed():
    v = check_spoken_response("The fare is €180.",
                              allowed_intents=ALLOWED,
                              client=guard_client(price_yes=0.8))
    assert v.action == "speak"  # figure present → verbatim rendering OK


def test_guardrail_out_of_intent_rephrased():
    v = check_spoken_response("I can also cancel your flight for you.",
                              allowed_intents=ALLOWED,
                              client=guard_client(intent_yes=0.2))
    assert v.action == "rephrase"


def test_guardrail_fallback_safety_keyword():
    v = check_spoken_response("If there is an emergency, stay calm.",
                              allowed_intents=ALLOWED)
    assert v.action == "handoff"
    assert v.engine == "fallback-rules"


def test_guardrail_fallback_price_content_rephrased():
    v = check_spoken_response("That ride costs 25 euros.",
                              allowed_intents=ALLOWED)
    assert v.action == "rephrase"
    assert v.engine == "fallback-rules"


def test_guardrail_fallback_clean_speaks():
    v = check_spoken_response("Your driver arrives in 10 minutes.",
                              allowed_intents=ALLOWED)
    assert v.action == "speak"
    assert v.engine == "fallback-rules"


def test_guardrail_fallback_on_jev_error():
    def transport(*args):
        return 503, {"error": "x"}
    c = JevClient(api_key="k", transport=transport)
    v = check_spoken_response("See you soon.", allowed_intents=ALLOWED, client=c)
    assert v.engine == "fallback-rules"
    assert any("unavailable" in f for f in v.flags)


def test_guardrail_rejects_empty_text_and_intents():
    with pytest.raises(ValueError):
        check_spoken_response("  ", allowed_intents=ALLOWED)
    with pytest.raises(ValueError):
        check_spoken_response("hi", allowed_intents=())
