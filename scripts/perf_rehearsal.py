#!/usr/bin/env python3
"""Run the DDPortugal performance baseline and regenerate
docs/ddportugal-performance-baseline.md. Exit 1 if budget check fails."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.perf_rehearsal import render_markdown, run_performance  # noqa: E402

REPORT = ROOT / "docs" / "ddportugal-performance-baseline.md"


def main() -> int:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
    result = run_performance(n_bookings=n)
    REPORT.write_text(render_markdown(result), encoding="utf-8")
    print(f"throughput {result['throughput_per_s']}/s, "
          f"avg arc {result['avg_arc_ms']} ms, "
          f"budget {'PASS' if result['budget_ok'] else 'FAIL'}")
    return 0 if result["budget_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
