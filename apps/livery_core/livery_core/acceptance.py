"""DDPortugal BRD acceptance harness (Phase 107).

Every requirement ID in the BRD maps to an executable check against the
shipped modules. The harness runs each check and emits a PASS/FAIL/ENV
report — ENV means environment-blocked (provider credentials), never
silently counted as pass. This is the evidence pack for acceptance
testing: it proves behaviour from running code, not from documents.

Checks are smoke-level by design: deep behaviour lives in each module's
own test-suite; this harness proves the requirement is WIRED and
reachable end-to-end at the API surface a tester would use.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

T0 = datetime(2027, 11, 9, 10, 0, tzinfo=timezone.utc)


@dataclass(frozen=True)
class AcceptanceResult:
    req_id: str
    status: str            # PASS | ENV | FAIL
    evidence: str


def _run(req_id: str, fn) -> AcceptanceResult:
    try:
        return AcceptanceResult(req_id, "PASS", fn())
    except EnvironmentBlocked as e:
        return AcceptanceResult(req_id, "ENV", str(e))
    except Exception as e:  # noqa: BLE001 — failure is data
        return AcceptanceResult(req_id, "FAIL", f"{type(e).__name__}: {e}")


class EnvironmentBlocked(RuntimeError):
    pass


# ---------------------------------------------------------------- checks

def _web_01():
    from decimal import Decimal as D
    from livery_core.rate_engine.engine import (
        QuoteContext, RateRule, RuleModel, Zone, price)
    z = Zone("lisbon", ((38.6, -9.4), (38.6, -9.0),
                        (38.8, -9.0), (38.8, -9.4)))
    rules = [RateRule("airport-fixed", RuleModel.FIXED, D(8500),
                      priority=10, zones=(z,),
                      service_classes=("sedan",))]
    ctx = QuoteContext(tenant="ddportugal", currency="EUR",
                       service_class="sedan", base_minor=5000,
                       pickup_at=T0, pickup_lat=38.72,
                       pickup_lng=-9.14, lead_minutes=2880)
    q = price(ctx, rules)
    assert q.final_minor == 8500 and q.applied, \
        "quote must be reproducible with an applied-rule trace"
    return f"quote {q.final_minor} minor, rule {q.applied[0].rule} applied"


def _chn_04():
    from livery_core.dedupe import Enquiry
    from livery_core.dedupe_gate import GateVerdict, dedupe_gate
    e1 = Enquiry("E1", "Rui Costa", "+351912345678", T0, "airport transfer")
    e2 = Enquiry("E2", "Rui Costa", "912345678", T0 + timedelta(hours=1),
                 "airport transfer")
    r = dedupe_gate(e2, [e1])
    assert r.verdict == GateVerdict.WARN and r.matches
    return f"duplicate flagged ({r.matches[0].ref}, {r.matches[0].score})"


def _prt_03_05():
    from livery_core.partner_policy import PartnerPolicy, check_booking
    p = PartnerPolicy(partner_ref="HOTEL-RITZ",
                      allowed_services=frozenset({"airport transfer"}),
                      booking_cutoff_minutes=120,
                      credit_limit_minor=100000)
    ok = check_booking(p, service="airport transfer",
                       pickup_at=T0 + timedelta(hours=5), now=T0,
                       amount_minor=10000, outstanding_minor=0)
    assert ok.allowed
    blocked = check_booking(p, service="yacht tour",
                            pickup_at=T0 + timedelta(hours=5), now=T0,
                            amount_minor=1000)
    assert not blocked.allowed and blocked.blockers
    return "account booking allowed; restricted service blocked with reason"


def _bkg_04_08():
    from livery_core.dispatch.cancellation import (
        CancellationPolicy, FeeType, charge_for)
    pol = CancellationPolicy(name="std", free_until_hours=24,
                             late_fee_type=FeeType.PERCENT,
                             late_fee_value=5000)
    c = charge_for(pol, price_minor=10000,
                   pickup_at=T0 + timedelta(hours=12),
                   cancelled_at=T0, outcome="cancelled")
    assert c.fee_minor == 5000 and c.reason
    return f"late cancellation fee {c.fee_minor} with visible policy"


def _dsp_03_06():
    from livery_core.dispatch.conflicts import (
        AssignmentWindow, Mode, detect_conflicts)
    w1 = AssignmentWindow("B1", "drv-1", T0, T0 + timedelta(hours=1))
    w2 = AssignmentWindow("B2", "drv-1", T0 + timedelta(minutes=45),
                          T0 + timedelta(hours=2))
    out = detect_conflicts(w2, [w1], buffer_minutes=30, mode=Mode.WARN)
    assert any(c.kind.value == "overlap" for c in out)
    return "overlap flagged; buffer mode warn/prevent available"


def _trk_04():
    from livery_core.geo.share_links import LinkError, LinkRegistry
    reg = LinkRegistry(default_window_minutes=60)
    raw, link = reg.issue(booking_ref="B1", audience="passenger",
                          purpose="tracking", trip_start=T0)
    reg.on_trip_completed("B1", at=T0 + timedelta(minutes=30))
    try:
        link.validate(raw, T0 + timedelta(minutes=31))
    except LinkError:
        return "link revoked at trip completion — no ongoing access"
    raise AssertionError("revoked link still validated")


def _fin_03():
    from livery_core.profitability import (
        ContributionPolicy, CostLedger)
    from livery_core.profitability.close import BillingCloser, RideSnapshot
    ledger = CostLedger()
    e = ledger.record(actor="ops", at=T0, booking_ref="B1",
                      category="driver", amount_minor=6000, currency="EUR")
    ledger.approve(e.entry_id, actor="fin", reason="ok", at=T0)
    row = BillingCloser(ledger=ledger,
                        policy=ContributionPolicy(version="ddpt-2026-01")
                        ).close(
        RideSnapshot(booking_ref="B1", status="INVOICED", currency="EUR",
                     final_minor=45000, tenant="ddportugal"),
        allocated_minor=3000, closed_on=date(2027, 11, 10))
    assert row["contribution_minor"] == 45000 - 6000 - 3000
    return f"contribution {row['contribution_minor']} at policy {row['policy_version']}"


def _fin_07():
    from livery_core.operator_tools.pt_invoicing import (
        InvoiceLine, PTInvoice, SeriesRegister, to_moloni_json)
    reg = SeriesRegister()
    reg.open_series("FT 2027")
    inv = PTInvoice(series="FT 2027", number=reg.issue_number("FT 2027"),
                    issued_on=date(2027, 11, 9),
                    seller_nif=_nif("50123456"),
                    customer_nif=_nif("20123456"),
                    customer_name="Hotel Ritz Lda",
                    lines=(InvoiceLine("Transfer", Decimal("1"), 8500, 2300),))
    payload = to_moloni_json(inv)
    assert payload["gross_total"] == "104.55"
    return "AT-shaped invoice (NIF-checked, per-line VAT) exported"


def _nif(prefix8: str) -> str:
    total = sum(int(prefix8[i]) * (9 - i) for i in range(8))
    check = 11 - (total % 11)
    return prefix8 + str(0 if check >= 10 else check)


def _inc_02():
    from livery_core.incentives import (
        GrowthTier, IncentiveProgram, evaluate)
    prog = IncentiveProgram(partner_ref="HOTEL-RITZ",
                            period_start=date(2027, 1, 1),
                            period_end=date(2027, 12, 31),
                            baseline_minor=400_000_00,
                            target_minor=500_000_00, currency="EUR",
                            tiers=(GrowthTier("bronze", 1000, 500_00),))
    ev = evaluate(prog, 448_000_00, on=date(2027, 6, 1))
    assert ev["tiers_reached"] == ["bronze"]
    return "growth tier evaluated with documented rule"


def _con_03():
    from livery_core.concierge_catalog import Catalog, Experience, Supplier
    c = Catalog()
    c.register_supplier(Supplier("sup-1", "Lisbon Yachts", "yacht",
                                 "ops@x.example", "NET30"))
    c.add_experience(Experience("exp-1", "sup-1", "Sail", "2h",
                                cost_minor=400_00, price_minor=650_00,
                                currency="EUR"))
    b = c.book(booking_id="b1", experience_id="exp-1",
               customer_ref="C1", when=date(2027, 11, 9), party_size=2)
    out = c.financial_outcome("b1")
    assert out["contribution_minor"] == 500_00
    assert b.status.value == "confirmed_internal"  # honest fulfillment
    return "experience contribution computed; internal-confirm labeled"


def _env_blocked(req_id: str, what: str):
    def fn():
        raise EnvironmentBlocked(what)
    return _run(req_id, fn)


CHECKS = {
    "WEB-01": _web_01, "CHN-04": _chn_04, "PRT-03/05": _prt_03_05,
    "BKG-04/08": _bkg_04_08, "DSP-03/06": _dsp_03_06, "TRK-04": _trk_04,
    "FIN-03": _fin_03, "FIN-07": _fin_07, "INC-02": _inc_02,
    "CON-03": _con_03,
}

ENV_ITEMS = {
    "CHN-02": "Meta app secret + leadgen webhook subscription",
    "FIN-08": "PSP sandbox credentials (Stripe/MB Way live test)",
    "FLTAPI-01": "flight-status provider subscription",
}


def run_acceptance() -> list[AcceptanceResult]:
    results = [_run(rid, fn) for rid, fn in CHECKS.items()]
    results += [_env_blocked(rid, what) for rid, what in ENV_ITEMS.items()]
    return results
