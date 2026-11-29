"""Jev calibration CLI tests — row mapping validation, report rendering,
CLI exit-code discipline."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.adapters.jev.calibrate import (  # noqa: E402
    RecordedDecision, calibrate, records_from_rows, render_report,
)

CLI = ROOT / "scripts" / "calibrate-jev.py"


def make_rows(n=40, conf=0.9, correct=True):
    return [{"intent_true": "transport",
             "intent_pred": "transport" if correct else "hotel",
             "confidence": conf, "complexity": 1,
             "action": "auto_quote", "outcome_ok": correct}
            for _ in range(n)]


# ---------------- records_from_rows ----------------

def test_rows_map_cleanly():
    recs = records_from_rows(make_rows(3))
    assert len(recs) == 3
    assert all(isinstance(r, RecordedDecision) for r in recs)
    assert recs[0].confidence == 0.9


def test_null_confidence_and_null_outcome_preserved():
    recs = records_from_rows([{"intent_true": "a", "intent_pred": "b",
                               "confidence": None, "complexity": 2,
                               "action": "human", "outcome_ok": None}])
    assert recs[0].confidence is None
    assert recs[0].outcome_ok is None


def test_out_of_range_confidence_rejected():
    with pytest.raises(ValueError, match="row 0"):
        records_from_rows([{"intent_true": "a", "intent_pred": "a",
                            "confidence": 1.4, "complexity": 1,
                            "action": "auto_quote", "outcome_ok": True}])


def test_missing_field_rejected_loudly():
    with pytest.raises(ValueError, match="row 1"):
        records_from_rows(make_rows(2)[:1] + [{"intent_pred": "x"}])


# ---------------- render_report ----------------

def test_report_renders_buckets_and_suggestion():
    rep = calibrate(records_from_rows(make_rows(40, conf=0.6, correct=True)))
    text = render_report(rep, "t1")
    assert "tenant t1" in text
    assert "[0.6,0.7)" in text
    assert "suggested auto-quote threshold: 0.60" in text
    assert "automate more" in text


def test_report_honest_none_rendering():
    rep = calibrate(records_from_rows(make_rows(10, conf=0.9)))
    text = render_report(rep, "t2")
    assert "suggested auto-quote threshold: none" in text
    assert "insufficient" in text
    # success rate is a real value here, not '-'
    assert "success 1.0000" in text


# ---------------- CLI end-to-end (subprocess) ----------------

def run_cli(*args):
    return subprocess.run([sys.executable, str(CLI)] + list(args),
                          capture_output=True, text=True)


def test_cli_happy_path_from_json():
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(make_rows(40, conf=0.6), f)
        path = f.name
    res = run_cli("--tenant", "t1", "--from-json", path)
    assert res.returncode == 0
    assert "tenant t1" in res.stdout
    assert "0.60" in res.stdout


def test_cli_refuses_zero_rows():
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump([], f)
        path = f.name
    res = run_cli("--tenant", "t1", "--from-json", path)
    assert res.returncode == 2
    assert "zero data" in res.stderr


def test_cli_refuses_malformed_rows():
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump([{"nope": 1}], f)
        path = f.name
    res = run_cli("--tenant", "t1", "--from-json", path)
    assert res.returncode == 4
    assert "malformed" in res.stderr


def test_cli_usage_error_without_args():
    res = run_cli()
    assert res.returncode == 2
    assert "Usage" in res.stderr
