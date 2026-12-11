"""Phase AZ — GA-tenant onboarding playbook + demo-day script validation.

Structural tests: every symbol referenced in the playbook exists, the demo
script runs and exits 0, and output is deterministic (ignoring wall-clock
timings).
"""

import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PLAYBOOK = REPO / "docs" / "migration" / "tenant-onboarding-playbook.md"
DEMO = REPO / "scripts" / "demo_day.py"

# ---------------------------------------------------------------------------
# Playbook symbol verification
# ---------------------------------------------------------------------------

_PLAYBOOK_SYMBOLS = {
    # Functions / methods
    "export_completeness",
    "synthetic_ga_export",
    "run_rehearsal",
    "run_scale_rehearsal",
    "render_cutover_report",
    "generate_runbook",
    "stage_import",
    "delta_summary",
    "reconcile_bookings",
    "cutover_gate",
    "sync_farm_in_booking",
    "apply_ops_assign",
    "apply_ops_settle",
    "record_settlement",
    "generate_statement",
    "weekly_statements",
    "create_batches",
    "transition_batch",
    "compose_for_event",
    "route_via_chatwoot",
    "build_batches",
    "build_statement",
    "render_markdown",
    "driver_capture_extra",
    "dispatch_map",
    "ride_track",
    "handle_webhook",
    "rows_checksum",
    "booking_content_hash",
    # Classes / data structures
    "GA_CSV_COLUMNS",
    "GA_STATUS_MAP",
    "CanonicalBooking",
    "CsvExportSource",
    "ImportBatch",
    "StagingRecord",
    "RehearsalResult",
    "ReconReport",
    "Discrepancy",
    "FarmSettlement",
    "PartnerStatement",
    "CurrencyBucket",
    "EarningLine",
    "PayoutBatch",
    "PositionFix",
    "PositionStore",
    "CentrifugoPublisher",
    "ChatwootClient",
    "NotificationRequest",
    "Event",
    "Channel",
    "SendResult",
    "ContactResult",
    "ConversationResult",
    "InboundEvent",
    # Exceptions
    "NotConfigured",
    "AdapterRowError",
    "PayoutError",
    "StatementError",
    "ChatwootNotConfigured",
    "ChatwootWebhookError",
    "IngestError",
    "SyncNotConfigured",
    # Scripts / files
    "scripts/new-tenant.sh",
    "fake_frappe",
    # Module paths referenced
    "livery_core.migration.rehearsal",
    "livery_core.migration.pipeline",
    "livery_core.migration.reconcile",
    "livery_core.migration.report",
    "livery_core.migration.runbook",
    "livery_core.adapters.transition.ga_adapter",
    "livery_core.adapters.telephony.notify",
    "livery_core.adapters.telephony.chatwoot",
    "livery_core.adapters.position_ingest",
    "livery_core.adapters.events",
    "livery_core.api.partner_sync",
    "livery_core.api.statement_api",
    "livery_core.api.payout_api",
    "livery_core.api.geo_api",
    "livery_core.api.contract",
    "livery_core.affiliates.statements",
    "livery_core.funds.payouts",
    "livery_core.dispatch.doctype.livery_ride.livery_ride",
    # Check names from rehearsal.py
    "export_completeness",
    "full_import_succeeded",
    "quarantine_not_silent",
    "reimport_idempotent",
    "delta_detected",
    "clean_nights",
    "no_money_mismatch",
    "no_missing_in_livery",
    "penny_exact",
    # Config keys
    "livery_farm_in_customer",
    "livery_farm_in_item",
    "livery_extra_items",
    # Discrepancy kinds
    "missing_in_livery",
    "missing_in_ga",
    "money_mismatch",
    "status_mismatch",
    # Event types
    "affiliate.statement_ready",
    "booking.created",
    # Status values
    "PASS",
    "PASS_WITH_GAPS",
    "FAIL",
    "GO",
    "NO-GO",
    # Payout statuses
    "DRAFT",
    "APPROVED",
    "PAID",
    "CANCELLED",
    # DocType names
    "Livery Farm Settlement",
    "Livery Payout Batch",
    "Livery Ride",
    "Sales Order",
    # Frappe methods
    "get_doc",
    "get_all",
    "insert",
    "save",
    # Other real identifiers
    "frappe_outbox",
    "frappe",
}


def _grep_py_symbol(symbol: str) -> bool:
    """Return True if `symbol` appears as a def/class/assignment/string in the
    livery_core tree."""
    core = REPO / "apps" / "livery_core" / "livery_core"
    patterns = [
        rf"^\s*(def|class)\s+{re.escape(symbol)}\b",
        rf"^\s*{re.escape(symbol)}\s*=",
        rf"['\"]{re.escape(symbol)}['\"]",
    ]
    for pat in patterns:
        result = subprocess.run(
            ["grep", "-r", "-E", pat, str(core)],
            capture_output=True, text=True,
        )
        if result.returncode == 0 and result.stdout.strip():
            return True
    return False


def _file_exists(path: str) -> bool:
    return (REPO / path).exists()


def _module_exists(dotted: str) -> bool:
    parts = dotted.replace(".", "/")
    py_file = REPO / "apps" / "livery_core" / f"{parts}.py"
    init_file = REPO / "apps" / "livery_core" / parts / "__init__.py"
    return py_file.exists() or init_file.exists()


def _symbol_verified(sym: str) -> bool:
    """Return True if the symbol is known to exist in the codebase."""
    # Scripts
    if sym.startswith("scripts/"):
        return _file_exists(sym)
    # Special cases (must come before generic module-path check)
    if sym == "fake_frappe":
        return _file_exists("tests/fake_frappe.py")
    if sym == "frappe":
        core = REPO / "apps" / "livery_core" / "livery_core"
        result = subprocess.run(
            ["grep", "-r", "-E", r"^\s*import\s+frappe\b", str(core)],
            capture_output=True, text=True,
        )
        return result.returncode == 0 and bool(result.stdout.strip())
    if sym == "frappe_outbox":
        return _module_exists("livery_core.adapters.frappe_outbox")
    if sym == "affiliate.statement_ready":
        core = REPO / "apps" / "livery_core" / "livery_core"
        result = subprocess.run(
            ["grep", "-r", "-F", sym, str(core)],
            capture_output=True, text=True,
        )
        return result.returncode == 0 and bool(result.stdout.strip())
    if sym in {"get_doc", "get_all", "insert", "save"}:
        return _file_exists("tests/fake_frappe.py")
    # Module paths
    if "." in sym and "/" not in sym:
        return _module_exists(sym)
    # Everything else: check as Python def/class/string
    return _grep_py_symbol(sym)


def test_playbook_references_real_symbols():
    assert PLAYBOOK.exists(), "playbook file missing"
    text = PLAYBOOK.read_text()
    missing = []
    for sym in _PLAYBOOK_SYMBOLS:
        if sym in text:
            if not _symbol_verified(sym):
                missing.append(f"{sym} (symbol missing)")
    assert not missing, f"Playbook references missing symbols: {missing}"


def test_playbook_exists():
    assert PLAYBOOK.exists()
    text = PLAYBOOK.read_text()
    assert "export_completeness" in text
    assert "run_rehearsal" in text
    assert "dual-currency" in text.lower() or "Dual-Currency" in text
    assert "rollback" in text.lower()
    assert "weekly_statements" in text or "weekly statement" in text.lower()


# ---------------------------------------------------------------------------
# Demo script validation
# ---------------------------------------------------------------------------

def _run_demo(market: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(DEMO), "--market", market],
        capture_output=True, text=True,
        cwd=str(REPO),
    )


def _strip_timings(text: str) -> str:
    """Remove wall-clock timing lines so we can compare structural output."""
    lines = []
    for line in text.splitlines():
        # Lines like "  generate               0.087s"
        if re.match(r"^\s+\w+\s+\d+\.\d+s$", line):
            continue
        lines.append(line)
    return "\n".join(lines)


@pytest.mark.parametrize("market", ["PT", "NG"])
def test_demo_runs_and_exits_zero(market: str):
    result = _run_demo(market)
    assert result.returncode == 0, f"demo exit {result.returncode}: {result.stderr}"
    out = result.stdout
    # Section banners
    assert "SCALE REHEARSAL" in out
    assert "END-TO-END LIFECYCLE" in out
    assert "DEMO COMPLETE" in out
    assert ">>> GO <<<" in out
    # Verdict section
    assert "Gate checks" in out
    # Lifecycle sections
    assert "1. Farm-in booking" in out
    assert "2. Dispatch assignment" in out
    assert "3. Settlement to INVOICED" in out
    assert "4. GPS position ingest" in out
    assert "5. Dispatch map" in out
    assert "6. Passenger notifications" in out
    assert "7. Driver extras capture" in out
    assert "8. Affiliate settlement" in out
    assert "9. Weekly affiliate statement" in out
    assert "10. Driver payout batch" in out
    assert "11. Idempotency check" in out
    # Money format
    if market == "PT":
        assert "EUR 150.00" in out
    else:
        assert "NGN 5,000.00" in out
    # Honest live-path labels
    assert "Live path:" in out
    # Currency segregation
    assert "never blended" in out.lower() or "Never blended" in out


def test_demo_deterministic():
    r1 = _run_demo("PT")
    r2 = _run_demo("PT")
    assert r1.returncode == 0
    assert r2.returncode == 0
    s1 = _strip_timings(r1.stdout)
    s2 = _strip_timings(r2.stdout)
    assert s1 == s2, "Demo output is not deterministic (timings excluded)"


# ---------------------------------------------------------------------------
# Content accuracy tests
# ---------------------------------------------------------------------------

def test_playbook_mentions_all_check_names():
    text = PLAYBOOK.read_text()
    checks = [
        "export_completeness",
        "full_import_succeeded",
        "quarantine_not_silent",
        "reimport_idempotent",
        "delta_detected",
        "clean_nights",
        "no_money_mismatch",
        "no_missing_in_livery",
        "penny_exact",
    ]
    for c in checks:
        assert c in text, f"playbook missing check name: {c}"


def test_playbook_mentions_real_module_paths():
    text = PLAYBOOK.read_text()
    modules = [
        "livery_core.migration.rehearsal",
        "livery_core.migration.pipeline",
        "livery_core.migration.reconcile",
        "livery_core.migration.report",
        "livery_core.migration.runbook",
        "livery_core.adapters.transition.ga_adapter",
        "livery_core.api.statement_api",
        "livery_core.api.payout_api",
    ]
    for m in modules:
        assert m in text, f"playbook missing module path: {m}"


def test_demo_ng_whatsapp_first():
    result = _run_demo("NG")
    assert result.returncode == 0
    assert "Primary channel: WHATSAPP" in result.stdout


def test_demo_pt_sms_or_email_first():
    result = _run_demo("PT")
    assert result.returncode == 0
    # PT booking.created uses SMS first per default_channel_policy
    assert "Primary channel: SMS" in result.stdout
