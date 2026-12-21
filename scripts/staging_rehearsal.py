#!/usr/bin/env python3
"""Run the DDPortugal staging rehearsal and regenerate
docs/ddportugal-staging-rehearsal.md. Exit 1 on NO-GO."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.staging_rehearsal import render_markdown, run_rehearsal  # noqa: E402

REPORT = ROOT / "docs" / "ddportugal-staging-rehearsal.md"


def main() -> int:
    report = run_rehearsal()
    REPORT.write_text(render_markdown(report), encoding="utf-8")
    print(f"verdict: {report['verdict']} "
          f"({report['gates_passed']} PASS, {report['gates_env']} ENV, "
          f"{len(report['gates_failed'])} FAIL)")
    return 0 if report["verdict"] == "GO" else 1


if __name__ == "__main__":
    raise SystemExit(main())
