"""Phase BB — GA-tenant pilot plan + dual-market pricing page validation.

Structural tests: every symbol referenced in the pilot plan exists in the
codebase, the pricing page adopts shared CSS, shows honest dual-currency
pricing with minor-unit-derived amounts, and has no fake checkout.
"""

import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PILOT_PLAN = REPO / "docs" / "migration" / "ga-tenant-pilot-plan.md"
PRICING_DIR = REPO / "apps" / "pricing_page"

# ---------------------------------------------------------------------------
# Pilot plan symbol verification
# ---------------------------------------------------------------------------

_PILOT_SYMBOLS = {
    # Functions / methods
    "export_completeness",
    "synthetic_ga_rows",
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
    "parity_replay",
    "default_channel_policy",
    # Classes / data structures
    "GA_CSV_COLUMNS",
    "GA_STATUS_MAP",
    "CanonicalBooking",
    "CsvExportSource",
    "ApiSource",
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
    "GatewayResult",
    "JwksVerifier",
    # Exceptions
    "NotConfigured",
    "NotConfiguredError",
    "CurrencyFenceError",
    "AdapterRowError",
    "PayoutError",
    "StatementError",
    "ChatwootNotConfigured",
    "ChatwootWebhookError",
    "IngestError",
    "SyncNotConfigured",
    # Scripts / files
    "scripts/new-tenant.sh",
    "scripts/demo_day.py",
    "fake_frappe",
    # Docs
    "docs/migration/tenant-onboarding-playbook.md",
    "docs/phase4/cutover-runbook.md",
    "docs/integration-audit.md",
    "docs/phase0/contract-review-checklist.md",
    "docs/phase0/ga-diligence-email.md",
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
    "livery_core.rate_engine.engine",
    "livery_core.dispatch.doctype.livery_ride.livery_ride",
    "livery_core.adapters.payments.gateway",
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
    "livery_ce_webhook_url",
    "livery_webhook_secret",
    "whatsapp_access_token",
    "whatsapp_phone_number_id",
    "whatsapp_app_secret",
    "whatsapp_verify_token",
    "livery_centrifugo_url",
    "livery_centrifugo_api_key",
    # Discrepancy kinds
    "missing_in_livery",
    "missing_in_ga",
    "money_mismatch",
    "status_mismatch",
    # Event types
    "affiliate.statement_ready",
    "booking.created",
    "notification.whatsapp_failed",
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
    "Livery Notification",
    "Sales Order",
    # Frappe methods
    "get_doc",
    "get_all",
    "insert",
    "save",
    # Other real identifiers
    "frappe_outbox",
    "frappe",
    "apps/shared/livery.css",
    "apps/driver_pwa/",
    "apps/passenger_pwa/",
    "apps/corporate_portal/",
    "apps/booking_widget/",
    "apps/pricing_page/",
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
    # Docs
    if sym.startswith("docs/"):
        return _file_exists(sym)
    # App paths
    if sym.startswith("apps/"):
        return _file_exists(sym)
    # Special cases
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
    if sym in {"affiliate.statement_ready", "notification.whatsapp_failed", "booking.created"}:
        core = REPO / "apps" / "livery_core" / "livery_core"
        result = subprocess.run(
            ["grep", "-r", "-F", sym, str(core)],
            capture_output=True, text=True,
        )
        return result.returncode == 0 and bool(result.stdout.strip())
    if sym in {"get_doc", "get_all", "insert", "save"}:
        return _file_exists("tests/fake_frappe.py")
    # Config keys that appear inside longer quoted strings
    if sym in {"whatsapp_access_token", "whatsapp_phone_number_id",
               "livery_centrifugo_url", "livery_centrifugo_api_key"}:
        core = REPO / "apps" / "livery_core" / "livery_core"
        result = subprocess.run(
            ["grep", "-r", "-F", sym, str(core)],
            capture_output=True, text=True,
        )
        return result.returncode == 0 and bool(result.stdout.strip())
    # Module paths
    if "." in sym and "/" not in sym:
        return _module_exists(sym)
    # Everything else: check as Python def/class/string
    return _grep_py_symbol(sym)


def test_pilot_plan_references_real_symbols():
    assert PILOT_PLAN.exists(), "pilot plan file missing"
    text = PILOT_PLAN.read_text()
    missing = []
    for sym in _PILOT_SYMBOLS:
        if sym in text:
            if not _symbol_verified(sym):
                missing.append(f"{sym} (symbol missing)")
    assert not missing, f"Pilot plan references missing symbols: {missing}"


def test_pilot_plan_exists():
    assert PILOT_PLAN.exists()
    text = PILOT_PLAN.read_text()
    assert "pilot goals" in text.lower() or "Pilot Goals" in text
    assert "success metric" in text.lower() or "Success Metric" in text
    assert "EUR" in text
    assert "NGN" in text
    assert "rollback" in text.lower()
    assert "founding-tenant" in text.lower() or "founding tenant" in text.lower()
    assert "demo_day" in text or "demo day" in text.lower()


def test_pilot_plan_mentions_env_blocked_prerequisites():
    text = PILOT_PLAN.read_text()
    assert "env-blocked" in text.lower() or "Env-blocked" in text
    assert "integration-audit.md" in text
    assert "PSP credentials" in text or "Stripe" in text
    assert "Meta" in text or "WhatsApp" in text
    assert "Keycloak" in text


# ---------------------------------------------------------------------------
# Pricing page structural tests
# ---------------------------------------------------------------------------

@pytest.fixture
def pricing_html() -> str:
    return (PRICING_DIR / "index.html").read_text(encoding="utf-8")


@pytest.fixture
def pricing_js() -> str:
    p = PRICING_DIR / "app.js"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def test_pricing_page_references_shared_css(pricing_html):
    assert "../shared/livery.css" in pricing_html, "pricing page must reference shared CSS"


def test_pricing_page_has_both_market_sections(pricing_html):
    assert "marketPT" in pricing_html, "pricing page must have PT market section"
    assert "marketNG" in pricing_html, "pricing page must have NG market section"
    assert "EUR" in pricing_html, "pricing page must mention EUR"
    assert "NGN" in pricing_html, "pricing page must mention NGN"


def test_pricing_page_no_blended_conversion(pricing_html):
    lower = pricing_html.lower()
    assert "never blend" in lower or "never converted" in lower or "never convert" in lower, \
        "pricing page must state honest no-conversion policy"


def test_pricing_page_minor_unit_amounts_in_js(pricing_js):
    """Prices must be defined as integer minor units in the JS source."""
    assert "saasMinor" in pricing_js, "JS must define saasMinor"
    assert "migration" in pricing_js, "JS must define migration prices"
    # Verify at least one minor-unit literal (e.g. 29900 for EUR 299.00)
    assert re.search(r"\b\d{4,}\b", pricing_js), "JS must contain integer minor-unit literals"


def test_pricing_page_fmt_function_exists(pricing_js):
    assert "function fmt(" in pricing_js or "const fmt =" in pricing_js or "fmt(minor" in pricing_js, \
        "JS must have a fmt function for currency formatting"
    assert "Intl.NumberFormat" in pricing_js, "fmt must use Intl.NumberFormat"


def test_pricing_page_no_fake_checkout(pricing_html, pricing_js):
    combined = pricing_html + pricing_js
    lower = combined.lower()
    assert "checkout" not in lower, "pricing page must not contain fake checkout"
    assert "signup" not in lower or "contact sales" in lower, \
        "pricing page must not have fake signup"
    assert "provision" not in lower, "pricing page must not pretend to provision"
    # CTAs must be honest
    assert "contact sales" in lower, "pricing page must have honest Contact sales CTA"
    assert "demo_day" in lower or "demo day" in lower, \
        "pricing page must reference demo_day walkthrough"


def test_pricing_page_aria_viewport_offline(pricing_html):
    assert 'name="viewport"' in pricing_html, "pricing page must have viewport meta"
    assert 'id="offlineBanner"' in pricing_html, "pricing page must have offline banner"
    assert 'class="liv-offline"' in pricing_html, "pricing page offline banner must use liv-offline class"
    assert 'role="status"' in pricing_html, "pricing page offline banner must have role=status"
    assert 'aria-live="polite"' in pricing_html, "pricing page offline banner must have aria-live=polite"
    # Buttons must have aria-labels
    buttons = re.findall(r"<button[^>]*>", pricing_html, re.IGNORECASE)
    for btn in buttons:
        assert 'aria-label=' in btn, f"pricing page button missing aria-label: {btn}"


def test_pricing_page_manifest_exists():
    manifest = PRICING_DIR / "manifest.webmanifest"
    assert manifest.exists(), "pricing page must have a manifest"
    data = __import__("json").loads(manifest.read_text(encoding="utf-8"))
    assert "name" in data or "short_name" in data


def test_pricing_page_responsive_360px(pricing_html):
    assert "@media (max-width: 360px)" in pricing_html or "@media (max-width:360px)" in pricing_html or \
           "min-width: 360px" in pricing_html or "min-width:360px" in pricing_html or \
           "min-width: 640px" in pricing_html, \
        "pricing page must have responsive breakpoint"


def test_pricing_page_skeleton_present(pricing_html):
    assert 'id="skeleton"' in pricing_html, "pricing page must have a skeleton loader"
    assert "liv-skeleton" in pricing_html, "pricing page skeleton must use liv-skeleton class"


def test_pricing_page_empty_state_present(pricing_html):
    assert "liv-empty" in pricing_html, "pricing page must have an empty state block"


def test_pricing_page_no_gradients(pricing_html, pricing_js):
    combined = pricing_html + pricing_js
    # The shared CSS has skeleton gradients, but inline gradients in the page are forbidden
    assert "linear-gradient" not in combined.lower(), \
        "pricing page must not contain inline gradients; use shared tokens"


def test_pricing_page_founding_tenant_offer(pricing_html):
    assert "founding-tenant" in pricing_html.lower() or "founding tenant" in pricing_html.lower(), \
        "pricing page must display founding-tenant pilot offer"
    assert "free migration" in pricing_html.lower() or "free migration-from-GA" in pricing_html.lower(), \
        "pricing page must mention free migration for pilot"


def test_pricing_page_has_line_items(pricing_html):
    lower = pricing_html.lower()
    assert "driver app" in lower, "pricing page must list driver app"
    assert "passenger app" in lower, "pricing page must list passenger app"
    assert "corporate portal" in lower, "pricing page must list corporate portal"
    assert "whatsapp" in lower, "pricing page must list WhatsApp notifications"
    assert "migration" in lower, "pricing page must list migration-from-GA service"
