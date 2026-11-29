"""Jev intake + calibration tests — canonical events, provenance payloads,
calibration buckets, threshold suggestions, insufficient-data honesty."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.adapters.events import EVENT_TYPES  # noqa: E402
from livery_core.adapters.jev import (  # noqa: E402
    ConciergeIntake, JevClient, RecordedDecision, RoutingThresholds, calibrate,
)


def triage_client(intent="transport", intent_p=0.92, complexity="1"):
    probs_choice = {i: (intent_p if i == intent else round((1 - intent_p) / 4, 3))
                    for i in ("transport", "dining", "hotel", "multi_service", "unclear")}
    probs_score = {str(l): (0.9 if str(l) == complexity else 0.025) for l in range(1, 6)}
    def transport(method, path, payload, headers, timeout):
        return 200, {"probabilities": dict(
            probs_choice if payload["type"] == "choice" else probs_score)}
    return JevClient(api_key="k", transport=transport)


def guard_client(handoff_yes=0.05):
    def transport(method, path, payload, headers, timeout):
        q = payload["question"]
        if "handed to a human" in q:
            probs = {"yes": handoff_yes, "no": 1 - handoff_yes}
        elif "allowed intents" in q:
            probs = {"yes": 0.9, "no": 0.1}
        else:
            probs = {"yes": 0.05, "no": 0.95}
        return 200, {"probabilities": probs}
    return JevClient(api_key="k", transport=transport)


ALLOWED = ("create_booking", "status_lookup", "cancel_request")


# ---------------- intake: canonical events ----------------

def test_new_event_types_in_catalog():
    assert "concierge.request_triaged" in EVENT_TYPES
    assert "voice.response_gated" in EVENT_TYPES


def test_handle_message_emits_event_with_provenance():
    intake = ConciergeIntake(tenant="t1", client=triage_client())
    result, event = intake.handle_message("Airport transfer at 6 AM",
                                          channel="whatsapp")
    assert result.action == "auto_quote"
    assert event.type == "concierge.request_triaged"
    d = event.to_dict()
    assert d["payload"]["engine"] == "jev"
    assert d["payload"]["intent"] == "transport"
    assert d["payload"]["confidence"] is not None
    assert d["payload"]["action"] == "auto_quote"
    assert d["tenant"] == "t1"


def test_handle_message_fallback_confidence_is_honest_none():
    intake = ConciergeIntake(tenant="t1")   # no client → fallback rules
    result, event = intake.handle_message("Need a hotel tonight", channel="voice")
    assert result.engine == "fallback-rules"
    d = event.to_dict()
    assert d["payload"]["engine"] == "fallback-rules"
    assert d["payload"]["confidence"] is None   # honest absence, not a fake 1.0
    assert d["payload"]["action"] == "llm_assist"


def test_handle_message_rejects_unknown_channel():
    intake = ConciergeIntake(tenant="t1")
    with pytest.raises(ValueError, match="channel"):
        intake.handle_message("hello", channel="pigeon")


def test_intake_requires_tenant():
    with pytest.raises(ValueError, match="tenant"):
        ConciergeIntake(tenant="")


def test_clean_response_emits_no_event():
    intake = ConciergeIntake(tenant="t1", client=guard_client(),
                             allowed_intents=ALLOWED)
    verdict, event = intake.handle_outgoing_response("Your driver is close.")
    assert verdict.action == "speak"
    assert event is None


def test_gated_response_emits_audit_event():
    intake = ConciergeIntake(tenant="t1", client=guard_client(handoff_yes=0.5),
                             allowed_intents=ALLOWED)
    verdict, event = intake.handle_outgoing_response("Something happened.")
    assert verdict.action == "handoff"
    assert event is not None
    d = event.to_dict()
    assert d["type"] == "voice.response_gated"
    assert d["payload"]["action"] == "handoff"
    assert d["payload"]["engine"] == "jev"


# ---------------- calibration ----------------

def make_records(n=40, conf=0.9, correct=True):
    out = []
    for i in range(n):
        pred = "transport" if correct else "hotel"
        out.append(RecordedDecision(
            intent_true="transport", intent_pred=pred,
            confidence=conf, complexity=1, action="auto_quote",
            outcome_ok=correct))
    return out


def test_calibrate_buckets_and_ece():
    recs = make_records(20, conf=0.9, correct=True) + \
           make_records(20, conf=0.6, correct=False)
    rep = calibrate(recs)
    assert rep.n_records == 40
    non_empty = [b for b in rep.buckets if b.count]
    assert len(non_empty) == 2
    assert rep.expected_calibration_error is not None
    # bucket at 0.9: accuracy 1.0 vs conf 0.9; at 0.6: accuracy 0.0 vs 0.6
    assert rep.expected_calibration_error == round((20 * 0.1 + 20 * 0.6) / 40, 4)


def test_calibrate_auto_quote_success_rate():
    recs = make_records(8, conf=0.9, correct=True) + \
           make_records(2, conf=0.9, correct=False)
    rep = calibrate(recs)
    assert rep.auto_quote_count == 10
    assert rep.auto_quote_success_rate == 0.8


def test_calibrate_outcome_unknown_excluded_from_rate():
    recs = make_records(5, conf=0.9, correct=True)
    recs = recs + [RecordedDecision("transport", "transport", 0.9, 1,
                                    "auto_quote", None)]
    rep = calibrate(recs)
    assert rep.auto_quote_count == 6
    assert rep.auto_quote_success_rate == 1.0   # only the 5 scored count


def test_calibrate_suggests_lowering_when_low_band_proven():
    # 40/40 correct at 0.60 — the proven floor is BELOW the current 0.80
    rep = calibrate(make_records(40, conf=0.6, correct=True))
    assert rep.suggested_threshold == 0.6
    assert "automate more" in rep.suggestion_reason


def test_calibrate_suggests_raising_when_only_high_band_proven():
    # all records at 0.85 — nothing below 0.85 has been observed succeeding
    rep = calibrate(make_records(40, conf=0.85, correct=True))
    assert rep.suggested_threshold == 0.85
    assert "raise" in rep.suggestion_reason


def test_calibrate_refuses_suggestion_on_small_sample():
    rep = calibrate(make_records(10, conf=0.9, correct=True))
    assert rep.suggested_threshold is None
    assert "insufficient" in rep.suggestion_reason


def test_calibrate_no_qualifying_threshold_keeps_humans():
    # evenly wrong everywhere — no floor reaches 95%
    recs = []
    for i in range(30):
        correct = i % 2 == 0
        recs.append(RecordedDecision("transport",
                                     "transport" if correct else "hotel",
                                     0.5 + (i % 5) * 0.1, 1, "auto_quote",
                                     correct))
    rep = calibrate(recs)
    assert rep.suggested_threshold is None
    assert "keep humans" in rep.suggestion_reason


def test_calibrate_empty_records_rejected():
    with pytest.raises(ValueError, match="zero data"):
        calibrate([])


def test_calibrate_fallback_records_excluded_from_suggestion():
    # confidence=None records (fallback) must not feed threshold math
    recs = [RecordedDecision("transport", "transport", None, 3,
                             "llm_assist", True) for _ in range(40)]
    rep = calibrate(recs)
    assert rep.suggested_threshold is None   # no labeled jev records at all
    assert rep.expected_calibration_error is None
