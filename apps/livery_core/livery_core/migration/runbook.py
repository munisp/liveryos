"""Tenant-facing cutover runbook generator.

Turns a (real or rehearsal) cutover plan into an ordered, executable
Markdown runbook: preconditions, export, rehearsal, freeze, final delta,
cutover, parallel-run nights, rollback triggers, decommission. Every step
names the exact command or check — an ops engineer who has never seen the
codebase can execute it at 03:00.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

from .rehearsal import RehearsalResult


def generate_runbook(tenant: str, *,
                     rehearsal: Optional[RehearsalResult] = None,
                     cutover_date: Optional[date] = None,
                     clean_nights_required: int = 7) -> str:
    d0 = cutover_date or date.today()
    out = [
        f"# GA → LiveryOS Cutover Runbook — `{tenant}`",
        "",
        f"- **Cutover date (D0):** {d0:%Y-%m-%d}",
        f"- **Parallel run:** {clean_nights_required} clean nights required "
        f"({d0:%Y-%m-%d} → {d0 + timedelta(days=clean_nights_required - 1):%Y-%m-%d})",
        f"- **Verdict rule:** GO only when the LAST {clean_nights_required} "
        "nightly reconciliations are all clean",
        "",
        "## Phase 0 — Preconditions (before anything moves)",
        "",
        "- [ ] Gate 0 contract review signed "
        "(`docs/phase0/contract-review-checklist.md`)",
        "- [ ] GA export credentials confirmed working (test export of "
        "1 day's rows)",
        "- [ ] ERPNext bench migrated: `bench --site <site> migrate` "
        "(installs livery_* custom fields + DocTypes)",
        "- [ ] Site config set: `livery_ce_webhook_url`, "
        "`livery_webhook_secret`, `livery_farm_in_customer`, "
        "`livery_farm_in_item`, `livery_extra_items`",
        "- [ ] Outbox drain verified: one test event published to CE, "
        "`GET /webhooks/liveryos/stats` shows `processed >= 1`",
        "",
        "## Phase 1 — Export & completeness (D-14)",
        "",
        "- [ ] Full GA CSV export for ALL historical + future bookings",
        "- [ ] Run `export_completeness(rows)` — verdict must be PASS or "
        "PASS_WITH_GAPS (reservation + pickup coverage 100%)",
        "- [ ] Every FAIL completeness check resolved with GA or mapped "
        "in `GA_CSV_COLUMNS` aliases",
        "",
        "## Phase 2 — Rehearsal & sign-off (D-7)",
        "",
        "- [ ] `run_rehearsal(full, delta, tenant)` on the REAL export "
        "→ verdict GO",
        "- [ ] `render_cutover_report(result)` attached to the tenant "
        "sign-off ticket",
        "- [ ] Tenant signs the report (this is the go/no-go artifact)",
        "- [ ] Quarantined rows dispositioned one by one — fix & "
        "re-import, or documented as excluded",
        "",
    ]
    if rehearsal is not None:
        out += [
            "### Last rehearsal result",
            "",
            f"- Verdict: **{rehearsal.verdict}** "
            f"({sum(rehearsal.checks.values())}/{len(rehearsal.checks)} "
            "checks passing)",
            f"- Clean nights: {rehearsal.clean_nights}/"
            f"{clean_nights_required}",
            "",
        ]
        failing = [k for k, v in rehearsal.checks.items() if not v]
        if failing:
            out += ["- **FAILING CHECKS — DO NOT SCHEDULE CUTOVER:**"]
            out += [f"  - `{k}`" for k in failing]
            out.append("")
    out += [
        "## Phase 3 — Freeze & final delta (D-1)",
        "",
        "- [ ] 18:00 tenant-local: GA booking entry frozen (read-only "
        "notice to dispatchers)",
        "- [ ] Final GA export; `stage_import(delta_rows, seen_hashes=…)` "
        "— confirm `new + changed` matches the day's expected activity",
        "- [ ] `delta_summary` shows no unexplained changed rows "
        "(money drift on historical rows = stop, investigate)",
        "",
        f"## Phase 4 — Cutover (D0 {d0:%Y-%m-%d}, 02:00–04:00 tenant-local)",
        "",
        "- [ ] Booking channels (widget, corporate API, CE farm_in seam) "
        "pointed at LiveryOS",
        "- [ ] First native booking created in LiveryOS — verify it "
        "appears as `missing_in_ga` (expected) in tonight's reconcile",
        "- [ ] Driver PWA live for all chauffeurs (extras capture + "
        "offline queue active)",
        "- [ ] GA kept READ-ONLY for the whole parallel run — never "
        "decommission early",
        "",
        f"## Phase 5 — Parallel run (D0 → D+{clean_nights_required - 1})",
        "",
        "Every night, automated reconcile runs. A night is **clean** when "
        "there are no `missing_in_livery`, `money_mismatch`, or "
        "`status_mismatch` discrepancies (`missing_in_ga` = native "
        "bookings, expected and clean).",
        "",
        "| Night | Date | Clean? | Signed by |",
        "|---:|---|---|---|",
    ]
    for n in range(clean_nights_required):
        out.append(f"| {n} | {d0 + timedelta(days=n):%Y-%m-%d} | ☐ | |")
    out += [
        "",
        "## Phase 6 — Rollback triggers (any one = stop)",
        "",
        "- `money_mismatch` on ANY night → freeze cutover, audit the row, "
        "do NOT proceed until explained",
        "- `missing_in_livery` count > 0 two nights running → re-run "
        "delta import, escalate",
        "- Outbox `dead_lettered > 0` (`GET /api/ops/outbox/stats`) → "
        "webhook path broken; bookings are safe (durable store) but CE "
        "projection is stale",
        "- Full rollback: re-point channels to GA (still read-only live), "
        "re-import GA's own next-day export — no data is lost because GA "
        "was never written to during parallel run",
        "",
        "## Phase 7 — Verdict & decommission ("
        f"D+{clean_nights_required})",
        "",
        "- [ ] Last "
        f"{clean_nights_required} nights all clean → cutover GO",
        "- [ ] GA export pulled one final time for archive",
        "- [ ] GA subscription cancelled; tenant fully on LiveryOS+ERPNext",
        "- [ ] Weekly affiliate statements confirmed generating "
        "(`affiliate.statement_ready` events flowing)",
        "",
        "_Generated by livery_core.migration.runbook — rehearse first; "
        "the rehearsal report is the sign-off artifact._",
    ]
    return "\n".join(out)
