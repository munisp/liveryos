import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "apps" / "livery_core"))

from livery_core.affiliates.engine import (  # noqa: E402
    FarmRequest, Partner, settle_farm_in, settle_farm_out)
from livery_core.affiliates.statements import (  # noqa: E402
    StatementError, build_statement, render_markdown)
from livery_core.migration.rehearsal import (  # noqa: E402
    run_rehearsal, synthetic_ga_rows)
from livery_core.migration.report import render_cutover_report  # noqa: E402

P0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
P1 = datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc)


def _partner(ref="aff-01", split=Decimal("70")):
    return Partner(partner_ref=ref, direction="both",
                   split_pct=split, blocked=(), active=True)


def _req(ref, amount, ccy="EUR"):
    return FarmRequest(booking_ref=ref, tenant="lisboa_prime",
                       service_class="sedan",
                       amount_minor=amount, currency=ccy)


def _settle(req, partner, at):
    s = settle_farm_out(req, partner)
    return FarmSettlementProxy(s, at)


def FarmSettlementProxy(s, at):
    from dataclasses import replace
    return replace(s, settled_at=at)


def _farm_in(ref, amount, our_pct, ccy="EUR", at=P0):
    from dataclasses import replace
    s = settle_farm_in(_req(ref, amount, ccy), _partner(), Decimal(our_pct))
    return replace(s, settled_at=at)


# --- statements -------------------------------------------------------------

def test_statement_aggregates_per_currency_never_blended():
    p = _partner()
    settles = [
        _settle(_req("B-1", 10000), p, P0),                 # EUR farm-out 100.00
        _settle(_req("B-2", 5000, "NGN"), p, P0),           # NGN farm-out
        _farm_in("B-3", 8000, "60"),                        # EUR farm-in
    ]
    stmt = build_statement("lisboa_prime", "aff-01", P0, P1, settles)
    eur, ngn = stmt.bucket("EUR"), stmt.bucket("NGN")
    assert eur is not None and ngn is not None
    assert eur.farm_out_partner_minor == 7000               # 70% of 100.00
    assert eur.farm_in_our_minor == 4800                    # 60% of 80.00
    assert eur.net_minor == 4800 - 7000                     # we owe 22.00 EUR
    assert ngn.farm_out_partner_minor == 3500
    assert stmt.line_count == 3 and not stmt.unpriced_lines
    # idempotent: same inputs -> same statement id
    again = build_statement("lisboa_prime", "aff-01", P0, P1, settles)
    assert again.statement_id == stmt.statement_id


def test_statement_unpriced_lines_honestly_counted_not_zero():
    p = _partner(split=None)                                # per-booking quote
    settles = [_settle(_req("B-9", 12345), p, P0)]
    stmt = build_statement("lisboa_prime", "aff-01", P0, P1, settles)
    assert stmt.unpriced_lines == ("B-9",)
    assert stmt.buckets == ()                               # nothing priced
    md = render_markdown(stmt)
    assert "B-9" in md and "per-booking-quote" in md
    assert "0.00" not in md.split("Per-booking-quote")[0]   # no fake zeros


def test_statement_refuses_cross_partner_and_out_of_window():
    p = _partner()
    other = _settle(_req("X-1", 1000), _partner("aff-02"), P0)
    with pytest.raises(StatementError):
        build_statement("lisboa_prime", "aff-01", P0, P1, [other])
    late = _settle(_req("X-2", 1000), p, P1 + timedelta(days=2))
    with pytest.raises(StatementError):
        build_statement("lisboa_prime", "aff-01", P0, P1, [late])
    with pytest.raises(StatementError):
        build_statement("lisboa_prime", "aff-01", P1, P0, [])


def test_statement_markdown_net_and_no_penny_lost():
    p = _partner(split=Decimal("33.33"))
    settles = [_settle(_req(f"B-{i}", 10001), p, P0) for i in range(3)]
    stmt = build_statement("lisboa_prime", "aff-01", P0, P1, settles)
    eur = stmt.bucket("EUR")
    assert (eur.farm_out_partner_minor + eur.farm_out_operator_minor
            == 3 * 10001)                                   # no penny lost
    md = render_markdown(stmt)
    assert "Net (EUR)" in md and "we owe partner" in md
    assert stmt.statement_id.startswith("stmt_")


# --- cutover report ---------------------------------------------------------

def test_cutover_report_go_renders_all_checks():
    full = synthetic_ga_rows(10)
    delta = [dict(r) for r in full]
    delta.append({"Res No": "GA-90001", "Account": "Hotel Lisboa 1",
                  "Passenger": "Late Pax", "Date/Time": "12/20/2026 10:00",
                  "Pickup": "R. Nova 1", "Dropoff": "Airport",
                  "Vehicle Type": "sedan", "Status": "Confirmed",
                  "Total": "€30.00", "Ccy": "EUR"})
    res = run_rehearsal(full, delta, tenant="lisboa_prime",
                        clean_nights_required=7, simulate_nights=7)
    md = render_cutover_report(res)
    assert "Verdict: **GO**" in md
    for name in res.checks:
        assert f"`{name}`" in md
    assert "rehearsal-full" in md and "rehearsal-delta" in md
    assert "✅" in md and "❌" not in md


def test_cutover_report_nogo_prints_discrepancy_detail():
    full = synthetic_ga_rows(10)
    delta = [dict(r) for r in full]
    delta[0]["Total"] = "€999.99"
    res = run_rehearsal(full, delta, tenant="lisboa_prime",
                        clean_nights_required=7, simulate_nights=7)
    assert res.verdict == "NO-GO"
    md = render_cutover_report(res)
    assert "Verdict: **NO-GO**" in md
    assert "❌ FAIL" in md
    assert "money_mismatch" in md and "97449 minor" in md
