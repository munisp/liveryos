import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_frappe  # noqa: E402
from livery_core.api import statement_api  # noqa: E402
from livery_core.affiliates.statements import StatementError  # noqa: E402
from livery_core.migration.rehearsal import (  # noqa: E402
    run_rehearsal, synthetic_ga_rows)
from livery_core.migration.runbook import generate_runbook  # noqa: E402

T0 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)


def _fr():
    return fake_frappe.make_frappe()


def _record(fr, ref, partner, gross, p_share, o_share, ccy="EUR",
            direction="farm_out", when="2026-12-08 10:00:00"):
    return statement_api.record_settlement(
        ref, "lisboa_prime", partner, direction, gross,
        partner_minor=p_share, operator_minor=o_share, currency=ccy,
        settled_at=when, fr=fr)


# --- settlement recording ---------------------------------------------------

def test_record_settlement_idempotent_on_retry():
    fr = _fr()
    r1 = _record(fr, "B-1", "aff-01", 10000, 7000, 3000)
    r2 = _record(fr, "B-1", "aff-01", 10000, 7000, 3000)
    assert r1["created"] and not r2["created"]
    assert len(fr.get_all("Livery Farm Settlement", filters={})) == 1


def test_record_settlement_penny_check_enforced():
    fr = _fr()
    doc = fr.get_doc({
        "doctype": "Livery Farm Settlement",
        "settlement_key": "B-2:farm_out:aff-01",
        "booking_ref": "B-2", "tenant": "lisboa_prime",
        "partner_ref": "aff-01", "direction": "farm_out",
        "gross_minor": 10000, "partner_minor": 7000,
        "operator_minor": 2999, "currency": "EUR",
        "settled_at": "2026-12-08 10:00:00"})
    from livery_core.dispatch.doctype.livery_farm_settlement.livery_farm_settlement import LiveryFarmSettlement
    # validate via the doc class directly (fake bench runs validate hooks
    # only for Livery Ride; the money rule must hold regardless)
    doc2 = LiveryFarmSettlement()
    doc2.direction = "farm_out"
    doc2.settlement_key = "B-2:farm_out:aff-01"
    doc2.booking_ref = "B-2"
    doc2.partner_ref = "aff-01"
    doc2.gross_minor = 10000
    doc2.partner_minor = 7000
    doc2.operator_minor = 2999
    with pytest.raises(ValueError, match="add up to the total"):
        doc2.validate()


# --- statement generation on the bench --------------------------------------

def test_generate_statement_from_bench_rows():
    fr = _fr()
    _record(fr, "B-1", "aff-01", 10000, 7000, 3000)
    _record(fr, "B-2", "aff-01", 5000, 3500, 1500, ccy="NGN")
    _record(fr, "B-3", "aff-02", 8000, 5600, 2400)        # other partner
    stmt = statement_api.generate_statement(
        "aff-01", "lisboa_prime",
        "2026-12-01T00:00:00+00:00", "2026-12-31T23:59:59+00:00", fr=fr)
    assert stmt["line_count"] == 2                        # aff-02 excluded
    assert stmt["nets"] == {"EUR": -7000, "NGN": -3500}
    assert stmt["statement_id"].startswith("stmt_")
    # deterministic regeneration
    again = statement_api.generate_statement(
        "aff-01", "lisboa_prime",
        "2026-12-01T00:00:00+00:00", "2026-12-31T23:59:59+00:00", fr=fr)
    assert again["statement_id"] == stmt["statement_id"]
    assert "Affiliate Settlement Statement" in stmt["markdown"]


def test_generate_statement_window_excludes_outside_rows():
    fr = _fr()
    _record(fr, "B-1", "aff-01", 10000, 7000, 3000,
            when="2026-11-01 10:00:00")                   # before window
    stmt = statement_api.generate_statement(
        "aff-01", "lisboa_prime",
        "2026-12-01T00:00:00+00:00", "2026-12-31T23:59:59+00:00", fr=fr)
    assert stmt["line_count"] == 0 and stmt["nets"] == {}


def test_weekly_statements_emits_outbox_events():
    fr = _fr()
    _record(fr, "B-1", "aff-01", 10000, 7000, 3000)
    _record(fr, "B-2", "aff-02", 4000, 2800, 1200)
    result = statement_api.weekly_statements(fr=fr, today=T0)
    assert result["partners"] == 2 and len(result["emitted"]) == 2
    outbox = fr.get_all("Livery Event Outbox", filters={})
    assert len(outbox) == 2
    assert all(d.type == "affiliate.statement_ready" for d in outbox)
    payloads = [__import__("json").loads(d.payload) for d in outbox]
    refs = {p["partner_ref"] for p in payloads}
    assert refs == {"aff-01", "aff-02"}


def test_stats_honest_when_empty():
    fr = _fr()
    assert statement_api.stats(fr=fr) == {"settlements": 0, "partners": 0}


# --- runbook ----------------------------------------------------------------

def test_runbook_phases_in_order_and_tenant_named():
    md = generate_runbook("lisboa_prime", cutover_date=date(2026, 12, 20))
    assert "lisboa_prime" in md
    phases = [md.index(f"## Phase {n}") for n in range(8)]
    assert phases == sorted(phases)                       # strictly ordered
    assert "Rollback triggers" in md
    assert "money_mismatch" in md and "missing_in_livery" in md
    assert md.count("| 2026-12-2") >= 5                   # night table rows


def test_runbook_embeds_rehearsal_failures_loudly():
    full = synthetic_ga_rows(10)
    delta = [dict(r) for r in full]
    delta[0]["Total"] = "€999.99"
    res = run_rehearsal(full, delta, tenant="lisboa_prime",
                        clean_nights_required=7, simulate_nights=7)
    assert res.verdict == "NO-GO"
    md = generate_runbook("lisboa_prime", rehearsal=res,
                          cutover_date=date(2026, 12, 20))
    assert "NO-GO" in md
    assert "DO NOT SCHEDULE CUTOVER" in md
    assert "`no_money_mismatch`" in md


def test_runbook_clean_rehearsal_shows_go():
    full = synthetic_ga_rows(10)
    delta = [dict(r) for r in full]
    delta.append({"Res No": "GA-90001", "Account": "Hotel Lisboa 1",
                  "Passenger": "Late Pax", "Date/Time": "12/20/2026 10:00",
                  "Pickup": "R. Nova 1", "Dropoff": "Airport",
                  "Vehicle Type": "sedan", "Status": "Confirmed",
                  "Total": "€30.00", "Ccy": "EUR"})
    res = run_rehearsal(full, delta, tenant="lisboa_prime",
                        clean_nights_required=7, simulate_nights=7)
    md = generate_runbook("lisboa_prime", rehearsal=res)
    assert "Verdict: **GO**" in md
    assert "DO NOT SCHEDULE CUTOVER" not in md
