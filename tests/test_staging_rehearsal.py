"""Phase 110 — staging acceptance rehearsal pack."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.staging_rehearsal import render_markdown, run_rehearsal  # noqa: E402

REPORT = ROOT / "docs" / "ddportugal-staging-rehearsal.md"


class TestRehearsal:
    def test_verdict_is_go_with_no_failures(self):
        report = run_rehearsal()
        assert report["verdict"] == "GO"
        assert report["gates_failed"] == []
        assert report["gates_passed"] >= 12       # 10 acceptance + 2 arcs
        assert report["gates_env"] == 3           # provider creds only

    def test_env_gates_documented_not_counted_as_pass(self):
        report = run_rehearsal()
        env_gates = [g for g in report["gates"] if g["status"] == "ENV"]
        assert {g["gate"] for g in env_gates} == {
            "acceptance:CHN-02", "acceptance:FIN-08", "acceptance:FLTAPI-01"}

    def test_ops_arc_money_math_in_evidence(self):
        report = run_rehearsal()
        ops = next(g for g in report["gates"] if g["gate"] == "ops_arc")
        assert ops["status"] == "PASS"
        assert "contribution_minor" in ops["detail"]
        assert '"link_revoked": true' in ops["detail"]

    def test_sha256_stable(self):
        assert run_rehearsal()["sha256"] == run_rehearsal()["sha256"]

    def test_report_is_fresh(self):
        assert REPORT.exists(), "run scripts/staging_rehearsal.py"
        assert REPORT.read_text(encoding="utf-8") == \
            render_markdown(run_rehearsal())
