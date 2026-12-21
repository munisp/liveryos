#!/usr/bin/env python3
"""Regenerate docs/ddportugal-acceptance-report.md from the live
acceptance harness. CI (tests/test_acceptance.py) enforces freshness."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))
sys.path.insert(0, str(ROOT / "tests"))

from test_acceptance import REPORT, render_report  # noqa: E402


def main() -> int:
    text = render_report()
    REPORT.write_text(text, encoding="utf-8")
    fails = [l for l in text.splitlines() if "| FAIL |" in l]
    print(f"report written to {REPORT.relative_to(ROOT)}")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
