"""Jev decision-log tests — write-once labels, unlabeled sentinel exclusion,
provenance preservation, store honesty."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.adapters.jev import (  # noqa: E402
    JevClient, TriageResult, triage_request,
)
from livery_core.adapters.jev.decision_log import (  # noqa: E402
    CALIBRATION_SQL, UNLABELED, DecisionLogError, DecisionLogWriter,
    InMemoryDecisionLog, LabelConflictError, insert_params, label_params,
)


def result(intent="transport", conf=0.92, complexity=1, action="auto_quote"):
    class D:
        confidence = conf
    return TriageResult(intent=intent, complexity=complexity, action=action,
                        reason="test", engine="jev", decisions=(D(),))


# ---------------- pure builders ----------------

def test_insert_params_carries_unlabeled_sentinel():
    params = insert_params("t1", result())
    assert params[0] == "t1"
    assert params[2] == UNLABELED            # intent_true pending review
    assert params[3] == "transport"
    assert params[4] == 0.92
    assert params[7] is None                 # outcome unknown


def test_insert_params_fallback_confidence_is_null():
    r = TriageResult(intent="hotel", complexity=5, action="llm_assist",
                     reason="fallback", engine="fallback-rules", decisions=())
    params = insert_params("t1", r)
    assert params[4] is None                 # provenance, not fake confidence


def test_insert_params_rejects_unknown_engine():
    r = TriageResult(intent="hotel", complexity=1, action="human",
                     reason="x", engine="magic", decisions=())
    with pytest.raises(DecisionLogError, match="provenance"):
        insert_params("t1", r)


def test_label_params_validates_intent_taxonomy():
    with pytest.raises(DecisionLogError, match="taxonomy"):
        label_params(1, "spaceship", True)
    assert label_params(1, "transport", True) == ("transport", True, 1)


def test_label_params_rejects_bad_row_id():
    with pytest.raises(DecisionLogError, match="row id"):
        label_params(0, "transport", True)


# ---------------- writer honesty ----------------

def test_writer_refuses_without_executor():
    w = DecisionLogWriter()
    with pytest.raises(DecisionLogError, match="refusing"):
        w.log_decision("t1", result())


def test_writer_logs_and_labels():
    store = InMemoryDecisionLog()
    w = DecisionLogWriter(execute=store.execute)
    r = result()
    w.log_decision("t1", r)
    assert len(store.rows) == 1
    assert store.rows[0].intent_true == UNLABELED
    w.label(1, "hotel", outcome_ok=False)    # reviewer: prediction was wrong
    assert store.rows[0].intent_true == "hotel"
    assert store.rows[0].outcome_ok is False


def test_labels_are_write_once():
    store = InMemoryDecisionLog()
    w = DecisionLogWriter(execute=store.execute)
    w.log_decision("t1", result())
    w.label(1, "transport", outcome_ok=True)
    with pytest.raises(LabelConflictError, match="write-once"):
        w.label(1, "hotel", outcome_ok=False)
    assert store.rows[0].intent_true == "transport"   # unchanged


def test_pending_vs_calibration_views():
    store = InMemoryDecisionLog()
    w = DecisionLogWriter(execute=store.execute)
    w.log_decision("t1", result())
    w.log_decision("t1", result(intent="hotel", conf=0.6))
    assert len(store.pending("t1")) == 2
    assert store.calibration_rows("t1") == []        # nothing labeled yet
    w.label(1, "transport", outcome_ok=True)
    assert len(store.pending("t1")) == 1
    assert len(store.calibration_rows("t1")) == 1    # only graded truth


def test_calibration_sql_excludes_unlabeled():
    assert "intent_true <> 'unlabeled'" in CALIBRATION_SQL


def test_tenant_isolation_in_views():
    store = InMemoryDecisionLog()
    w = DecisionLogWriter(execute=store.execute)
    w.log_decision("t1", result())
    w.log_decision("t2", result())
    assert len(store.pending("t1")) == 1
    assert len(store.pending("t2")) == 1
    w.label(1, "transport", outcome_ok=True)
    assert store.calibration_rows("t2") == []        # t2 untouched


# ---------------- end-to-end with triage ----------------

def test_end_to_end_triage_to_log_to_calibration():
    def transport(method, path, payload, headers, timeout):
        if payload["type"] == "choice":
            probs = {i: 0.02 for i in ("dining", "hotel", "multi_service", "unclear")}
            probs["transport"] = 0.92
        else:
            probs = {str(l): 0.025 for l in range(1, 6)}
            probs["1"] = 0.9
        return 200, {"probabilities": probs}
    client = JevClient(api_key="k", transport=transport)
    res = triage_request("Airport transfer at 6 AM", client=client)
    store = InMemoryDecisionLog()
    w = DecisionLogWriter(execute=store.execute)
    w.log_decision("t1", res)
    assert store.rows[0].confidence == pytest.approx(0.92, abs=1e-3)
    w.label(1, "transport", outcome_ok=True)
    rows = store.calibration_rows("t1")
    assert len(rows) == 1
    assert rows[0].outcome_ok is True
