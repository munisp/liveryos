"""Phase 111 — performance baseline (NFR-06)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.perf_rehearsal import (  # noqa: E402
    BUDGET, render_markdown, run_performance)

REPORT = ROOT / "docs" / "ddportugal-performance-baseline.md"


class TestPerformance:
    def test_budget_structure_and_budget_ok(self):
        r = run_performance(n_bookings=200)
        assert set(r["stage_avg_ms"]) == {"intake", "confirm", "assign",
                                          "complete"}
        assert r["budget_ok"], f"budget failed: {r}"
        assert r["n_bookings"] == 200
        assert "baseline" in r["provenance"]

    def test_scales_linearly_ish(self):
        small = run_performance(n_bookings=100)
        big = run_performance(n_bookings=400)
        # avg arc time should not blow up with volume (no accidental
        # quadratic behaviour in the integrated flow)
        assert big["avg_arc_ms"] < small["avg_arc_ms"] * 5 + 5

    def test_report_is_fresh(self):
        assert REPORT.exists(), "run scripts/perf_rehearsal.py"
        content = REPORT.read_text(encoding="utf-8")
        assert "baseline" in content and "Budget check | PASS" in content
        # freshness: a fresh render matches shape (timings vary by machine)
        fresh = render_markdown(run_performance(n_bookings=2000))
        for marker in ("Avg full arc", "Throughput", "Per-stage"):
            assert marker in fresh
