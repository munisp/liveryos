"""Staging acceptance rehearsal (Phase 110) — DDPortugal go/no-go pack.

Runs the platform's own evidence chain as one rehearsal:
  1. the executable BRD acceptance harness (Phase 107);
  2. a full operational arc through the OpsService facade (Phase 108):
     intake → confirm → assign → milestones → tracking → completion
     → contribution projection;
  3. the marketing pipeline arc (Phase 109): lead → CRM → triage →
     conversion → KPI-02.

Verdict rules (like the migration rehearsal): PASS gates must all pass;
ENV items are tolerated but reported (they need provider credentials,
not code); any FAIL is NO-GO with the failing gate named.

Output is deterministic given the fixed rehearsal clock, so CI can
enforce the checked-in report's freshness.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

from .acceptance import run_acceptance
from .dispatch.cancellation import CancellationPolicy, FeeType
from .integration import OpsService
from .profitability import ContributionPolicy, CostLedger

CLOCK = datetime(2027, 12, 1, 10, 0, tzinfo=timezone.utc)


def _ops_arc() -> dict:
    ledger = CostLedger()
    svc = OpsService(
        ledger=ledger,
        contribution_policy=ContributionPolicy(version="ddpt-2026-01"),
        cancellation_policy=CancellationPolicy(
            name="std", free_until_hours=24,
            late_fee_type=FeeType.PERCENT, late_fee_value=5000))
    pickup = CLOCK + timedelta(days=2)
    svc.intake(ref="REH-1", customer="Rehearsal Guest",
               phone="+351910000001", service="airport transfer",
               pickup_at=pickup, currency="EUR", price_minor=8500)
    svc.confirm("REH-1", now=CLOCK)
    svc.assign("REH-1", chauffeur_ref="drv-reh", vehicle_ref="V-REH",
               start=pickup, end=pickup + timedelta(hours=1), now=CLOCK)
    raw, link = svc.issue_tracking_link(
        "REH-1", audience="passenger", purpose="rehearsal tracking",
        now=CLOCK)
    svc.milestone("REH-1", "onboard", pickup)
    e = ledger.record(actor="ops", at=CLOCK, booking_ref="REH-1",
                      category="driver", amount_minor=3000, currency="EUR")
    ledger.approve(e.entry_id, actor="fin", reason="ok", at=CLOCK)
    out = svc.complete("REH-1", at=pickup + timedelta(hours=1))
    row = out["projection"]
    link_dead = False
    try:
        link.validate(raw, pickup + timedelta(hours=2))
    except Exception:
        link_dead = True
    ok = (row["contribution_minor"] == 8500 - row["commission_minor"] - 3000
          and row["policy_version"] == "ddpt-2026-01"
          and out["links_revoked"] == 1 and link_dead
          and out["actuals"].completed_at is not None)
    return {"booking": "REH-1",
            "contribution_minor": row["contribution_minor"],
            "link_revoked": link_dead, "ok": ok}


def _marketing_arc() -> dict:
    from .adapters.marketing import InstagramLeadIntake
    from .crm_timeline import LeadTimeline
    from .marketing_pipeline import MarketingPipeline
    pipe = MarketingPipeline(
        intake=InstagramLeadIntake(verifier=lambda b, s: True),
        timeline=LeadTimeline())
    payload = {"entry": [{"changes": [{
        "field": "leadgen",
        "value": {"leadgen_id": "reh-lg-1", "platform": "ig",
                  "campaign_id": "camp-reh", "ad_id": "ad-reh",
                  "form_id": "f-1",
                  "field_data": [
                      {"name": "full_name", "values": ["Reh Lead"]},
                      {"name": "phone_number", "values": ["+351910000002"]},
                      {"name": "message", "values": ["airport transfer"]}]},
    }]}]}
    processed = pipe.ingest_webhook(payload, raw_body=b"x",
                                    signature="ok", at=CLOCK)
    conv = pipe.convert("reh-lg-1", booking_ref="REH-2",
                        at=CLOCK + timedelta(hours=2), actor="rehearsal")
    rep = pipe.kpi02_report()
    ok = (len(processed) == 1
          and conv.evidence["demand_origin"] == "platform_generated"
          and rep["by_campaign"]["camp-reh"]["converted"] == 1)
    return {"lead": "reh-lg-1", "converted": True,
            "ack": processed[0].ack.split(":")[0], "ok": ok}


def run_rehearsal() -> dict:
    acceptance = run_acceptance()
    gates = []
    for r in acceptance:
        gates.append({"gate": f"acceptance:{r.req_id}",
                      "status": r.status, "detail": r.evidence})
    ops = _ops_arc()
    gates.append({"gate": "ops_arc",
                  "status": "PASS" if ops["ok"] else "FAIL",
                  "detail": json.dumps(ops)})
    mkt = _marketing_arc()
    gates.append({"gate": "marketing_arc",
                  "status": "PASS" if mkt["ok"] else "FAIL",
                  "detail": json.dumps(mkt)})
    fails = [g for g in gates if g["status"] == "FAIL"]
    env = [g for g in gates if g["status"] == "ENV"]
    passed = [g for g in gates if g["status"] == "PASS"]
    verdict = "NO-GO" if fails else "GO"
    report = {
        "rehearsal": "ddportugal-staging",
        "clock": CLOCK.isoformat(),
        "verdict": verdict,
        "gates_passed": len(passed),
        "gates_env": len(env),
        "gates_failed": [g["gate"] for g in fails],
        "env_items": [g["gate"] for g in env],
        "gates": gates,
    }
    report["sha256"] = hashlib.sha256(
        json.dumps(gates, sort_keys=True).encode()).hexdigest()
    return report


def render_markdown(report: dict) -> str:
    lines = [
        "# DDPortugal — staging acceptance rehearsal",
        "",
        "GENERATED by `scripts/staging_rehearsal.py` from live code",
        "(`livery_core/staging_rehearsal.py`). Verdict rules: any FAIL is",
        "NO-GO; ENV items need provider credentials, not code.",
        "",
        f"**Verdict: {report['verdict']}** — "
        f"{report['gates_passed']} PASS, "
        f"{report['gates_env']} ENV, "
        f"{len(report['gates_failed'])} FAIL",
        "",
        f"sha256(gates): `{report['sha256']}`",
        "",
        "| Gate | Status | Detail |",
        "|---|---|---|",
    ]
    for g in report["gates"]:
        detail = g["detail"].replace("|", "\\|")
        lines.append(f"| {g['gate']} | {g['status']} | {detail} |")
    lines.append("")
    return "\n".join(lines)
