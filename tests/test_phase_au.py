"""Phase AU — Gate-1 cutover rehearsal at scale.

Tests the scale generator and the full pipeline run with per-stage
timings, penny-exact currency buckets, and go/no-go verdicts.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.migration.rehearsal import (  # noqa: E402
    synthetic_ga_export, run_scale_rehearsal)


# --- scale generator ---------------------------------------------------------

def test_synthetic_ga_export_determinism():
    a = synthetic_ga_export(1000, seed=42)
    b = synthetic_ga_export(1000, seed=42)
    assert a == b


def test_currency_segregation():
    rows = synthetic_ga_export(1000, seed=42)
    for r in rows:
        ccy = r.get("Ccy")
        assert ccy in ("EUR", "NGN")
    # No currency blending in the Total field
    for r in rows:
        total = r.get("Total", "")
        if total:
            has_eur = "€" in total or "EUR" in total
            has_ngn = "₦" in total or "NGN" in total
            assert not (has_eur and has_ngn), "Currency blending detected in Total"


# --- scale rehearsal ---------------------------------------------------------

def test_scale_run_produces_go():
    result = run_scale_rehearsal(n_bookings=2000, seed=42,
                                  tenant="scale_test")
    assert result["result"].verdict == "GO"
    assert result["counts"]["export_rows"] == 2000
    assert result["counts"]["eur_rows"] > 0
    assert result["counts"]["ngn_rows"] > 0
    assert "report" in result
    assert "runbook" in result
    assert result["result"].tenant == "scale_test"


def test_scale_run_nogo_on_money_drift():
    result = run_scale_rehearsal(n_bookings=1000, seed=42,
                                  inject_money_drift=True)
    assert result["result"].verdict == "NO-GO"
    assert not result["result"].checks["no_money_mismatch"]


def test_timings_dict_present():
    result = run_scale_rehearsal(n_bookings=500, seed=42)
    timings = result["timings"]
    expected_stages = [
        "generate", "completeness", "build_delta", "full_import",
        "reimport", "delta_import", "reconcile", "penny_exact",
        "report", "runbook",
    ]
    for stage in expected_stages:
        assert stage in timings, f"Missing timing for {stage}"
        assert isinstance(timings[stage], (int, float))
        assert timings[stage] >= 0


def test_scale_run_25k_produces_go():
    """Heavy scale rehearsal at the default export size (25 000 rows).

    The suite budget is ~3 min; if this test pushes the total over,
    reduce ``n_bookings`` here — the generator itself still defaults
    to 25 000.
    """
    result = run_scale_rehearsal(n_bookings=25000, seed=42)
    assert result["result"].verdict == "GO"
    assert result["counts"]["export_rows"] == 25000
    assert result["counts"]["eur_rows"] > 0
    assert result["counts"]["ngn_rows"] > 0
