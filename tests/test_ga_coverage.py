"""GA feature-coverage matrix validation (Phase 91).

- Every mapped evidence path must EXIST (regenerate catches deletions).
- The checked-in doc must match regeneration byte-for-byte — a stale
  parity claim fails CI, it never silently rots.
- The matrix is deterministic.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.review.coverage import (  # noqa: E402
    GA_FEATURE_SURFACE, generate_matrix, render_json, render_markdown,
)

DOC_MD = ROOT / "docs" / "ga-feature-coverage.md"
DOC_JSON = ROOT / "docs" / "ga-feature-coverage.json"


def test_matrix_has_meaningful_surface():
    # the GA feature surface is broad; a shrinking list is a red flag
    assert len(GA_FEATURE_SURFACE) >= 25


def test_every_feature_has_existing_evidence():
    matrix = generate_matrix(ROOT)
    assert matrix["uncovered"] == [], \
        f"GA features with no existing evidence: {matrix['uncovered']}"
    for row in matrix["rows"]:
        assert row["evidence"], row["feature"]
        for p in row["evidence"]:
            assert (ROOT / p).exists(), f"{row['feature']}: missing {p}"


def test_matrix_is_deterministic():
    assert render_json(generate_matrix(ROOT)) == \
        render_json(generate_matrix(ROOT))


def test_checked_in_doc_is_fresh():
    matrix = generate_matrix(ROOT)
    assert DOC_MD.read_text(encoding="utf-8") == render_markdown(matrix), \
        "docs/ga-feature-coverage.md is stale — run scripts/ga_feature_coverage.py"
    assert DOC_JSON.read_text(encoding="utf-8") == render_json(matrix)


def test_no_duplicate_features():
    names = [f.feature for f in GA_FEATURE_SURFACE]
    assert len(names) == len(set(names))
