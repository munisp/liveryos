#!/usr/bin/env python3
"""Regenerate docs/ga-feature-coverage.{md,json} from the code-verified
matrix in livery_core.review.coverage. Run after any module move/delete;
the test-suite enforces that the checked-in doc matches regeneration."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.review.coverage import (  # noqa: E402
    generate_matrix, render_json, render_markdown,
)


def main() -> int:
    matrix = generate_matrix(ROOT)
    md = render_markdown(matrix)
    js = render_json(matrix)
    (ROOT / "docs" / "ga-feature-coverage.md").write_text(md, encoding="utf-8")
    (ROOT / "docs" / "ga-feature-coverage.json").write_text(js, encoding="utf-8")
    print(f"coverage: {matrix['covered']}/{matrix['total_features']} "
          f"uncovered={matrix['uncovered']}")
    return 0 if not matrix["uncovered"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
