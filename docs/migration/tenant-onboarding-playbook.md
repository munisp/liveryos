# GA Tenant Onboarding Playbook — LiveryOS

Per-tenant migration guide for operations engineers. One tenant = one
GroundAlliance account moving to LiveryOS+ERPNext. Read this alongside the
cutover runbook (`docs/phase4/cutover-runbook.md`); this document is the
**operational playbook** (what to do), the runbook is the **timeline** (when to
do it).

Audience: ops engineers who may never have read the codebase. Every command and
function name is real — copy-paste the Python snippets into a bench console or
a management script. Where live credentials are required, the step says so
explicitly.

---

## 1. Prerequisites — what GA must give us

Before any import runs, the tenant must deliver these exports. The formats are
what `livery_core.adapters.transition.ga_adapter` can consume today.

| # | Export | Format | Minimum viable | Fatal gap |
|---|--------|--------|----------------|-----------|
| 1 | **Reservations (all)** | CSV with headers; one row per booking | All columns in `GA_CSV_COLUMNS` resolve on >=1 alias | No reservation IDs or no pickup datetimes |
| 2 | **Status values** | Plain-text column | Must map through `GA_STATUS_MAP` (case-insensitive) | Unknown statuses quarantine; too many = investigate |
| 3 | **Money values** | Symbol + decimal, e.g. `€123.45` or `₦50000.00` | Two-decimal currencies only (EUR, NGN, USD, GBP) | European format (`1.234,56`) quarantines — ask GA for US format |
| 4 | **Currency column** | `EUR`, `NGN`, … per row | Must be present on every row | Missing currency = fallback to USD (noted in quarantine) |
| 5 | **Datetime values** | `MM/DD/YYYY HH:MM` or ISO-8601 | Timezone resolved against tenant market (PT=WET, NG=WAT) | Unparseable datetimes quarantine |

> **Honest env-blocked note:** The actual CSV export is pulled from the
tenant's GA account. We do not have API access to GA (Gate 1 item 1
unresolved); the tenant or their GA admin must schedule the export and deliver
the file. `CsvExportSource` is the guaranteed path; `ApiSource` raises
`NotConfigured` until documented API docs + sandbox arrive.

### What we do NOT need (and will not wait for)

- Payment tokens / card-on-file — these NEVER export from any PSP. A re-capture
campaign runs in parallel (report Ch. 8 §8.3.1).
- Driver documents as scans — compliance dates as machine-readable text are
enough (`docs/phase0/export-completeness-checklist.md` row 7).

---

## 2. Gate-1 Rehearsal — exact commands

Gate 1 proves the export is machine-readable and the pipeline is idempotent.
Run these in a Python console on the bench (or in a management script with
`fr` injected).

### Step 2a — Load and completeness-check the export

```python
from livery_core.migration.rehearsal import export_completeness
import csv

with open("/path/to/ga_export.csv") as f:
    rows = list(csv.DictReader(f))

scorecard = export_completeness(rows)
print(scorecard["verdict"], scorecard["score"], scorecard["price_coverage"])
```

**Pass criteria:**
- `verdict` is `"PASS"` or `"PASS_WITH_GAPS"`
- `coverage:reservation_ids` = `True` (100% of rows have an ID)
- `coverage:pickup_datetimes` = `True` (100% of rows have a pickup time)

If `verdict` is `"FAIL"`, stop. Fix the export or map missing columns in
`GA_CSV_COLUMNS` aliases, then re-run.

### Step 2b — Full import (batch 1)

```python
from livery_core.migration.pipeline import stage_import

batch1, records1 = stage_import(rows, tenant="acme_lisboa", source_name="gate1-full")
print(batch1.imported, batch1.quarantined)
```

**Pass criteria:**
- `batch1.imported > 0` (we got bookings)
- Every quarantined row has an `error` string (`quarantine_not_silent`)

### Step 2c — Idempotent re-import (batch 2)

```python
seen = {r.external_id: r.content_hash for r in records1 if r.canonical}
batch2, records2 = stage_import(rows, tenant="acme_lisboa",
                                 source_name="gate1-reimport",
                                 seen_hashes=seen)
print(batch2.new, batch2.changed, batch2.unchanged)
```

**Pass criteria:**
- `batch2.new == 0` and `batch2.changed == 0` (nothing duplicated)
- `len(records2) == batch2.quarantined` (only quarantined rows re-appear)

### Step 2d — Delta import (batch 3)

Build a delta export (same rows + a week's realistic drift) and import it:

```python
# Build delta: add changed addresses and a few new bookings
import copy, random
rows_delta = copy.deepcopy(rows)
rng = random.Random(42)
for idx in rng.sample(range(len(rows_delta)), max(1, len(rows_delta)//50)):
    rows_delta[idx]["Pickup"] = rows_delta[idx]["Pickup"] + " (updated)"

# Add new rows
for i in range(max(1, len(rows)//100)):
    base = copy.deepcopy(rng.choice(rows))
    base["Res No"] = f"GA-NEW-{i:05d}"
    base["Date/Time"] = "12/25/2026 14:00"
    rows_delta.append(base)

batch3, records3 = stage_import(rows_delta, tenant="acme_lisboa",
                                 source_name="gate1-delta",
                                 seen_hashes=seen)
print(batch3.new, batch3.changed)
```

**Pass criteria:**
- `batch3.new + batch3.changed > 0` (delta detected)

### Step 2e — Parallel-run reconciliation (7 nights)

The LiveryOS side of the comparison comes from `rides_as_canonical()` —
loaded Livery Ride docs projected back to CanonicalBookings, so both sides
of the reconcile are the same shape with the same penny-exact money rules:

```python
from livery_core.migration.project import rides_as_canonical
from livery_core.migration.reconcile import reconcile_bookings
from livery_core.adapters.transition.ga_adapter import CsvExportSource
from datetime import date, timedelta

ga_side = CsvExportSource().import_rows(rows_delta).bookings
livery_side = (
    [r.canonical for r in records1 if r.canonical]
    + [r.canonical for r in records3 if r.canonical and r.external_id not in seen]
)

night0 = date(2026, 12, 11)
reports = []
for n in range(7):
    rep = reconcile_bookings(ga_side, livery_side, "acme_lisboa",
                              night0 + timedelta(days=n))
    reports.append(rep)
    print(rep.run_date, "clean=" , rep.clean,
          "missing=" , len(rep.by_kind("missing_in_livery")),
          "money=" , len(rep.by_kind("money_mismatch")))
```

**Pass criteria:**
- All 7 nights are `clean` (no `missing_in_livery`, no `money_mismatch`, no
`status_mismatch`)

### Step 2f — Full rehearsal (one call)

If the step-by-step above passes, the one-call rehearsal also passes:

```python
from livery_core.migration.rehearsal import run_rehearsal

result = run_rehearsal(rows, rows_delta, tenant="acme_lisboa",
                       clean_nights_required=7, simulate_nights=7)
print(result.verdict)   # "GO" or "NO-GO"
for name, ok in sorted(result.checks.items()):
    print(f"  {name}: {'PASS' if ok else 'FAIL'}")
```

### Step 2g — Scale rehearsal (synthetic, for pipeline timing)

Use the synthetic generator to measure wall-clock timings on your bench
hardware:

```python
from livery_core.migration.rehearsal import run_scale_rehearsal

scale = run_scale_rehearsal(n_bookings=25000, seed=42, tenant="bench_test")
for stage, secs in scale["timings"].items():
    print(f"{stage}: {secs}s")
print("Verdict:", scale["result"].verdict)
```

**Expectation:** On a VPS-sized bench (8 vCPU / 16 GB), the full 25k rehearsal
completes in <30 seconds. If it takes >120 seconds, scale the bench before
cutover day.

---

## 3. GO / NO-GO Criteria (mapped to rehearsal.py checks)

These are the exact check names from `RehearsalResult.checks`. Every check must
be `True` for a GO.

| Check name | What it proves | Source |
|------------|----------------|--------|
| `export_completeness` | Export has reservation IDs and pickup times for 100% of rows | `export_completeness()` |
| `full_import_succeeded` | At least one booking was imported | `stage_import()` batch 1 |
| `quarantine_not_silent` | Every bad row has an error string | `records1` inspection |
| `reimport_idempotent` | Re-importing the same export produces zero new/changed rows | `stage_import()` batch 2 |
| `delta_detected` | The delta export produces new or changed rows | `stage_import()` batch 3 |
| `clean_nights` | At least 7 consecutive clean reconciliation nights | `reconcile_bookings()` ×7 |
| `no_money_mismatch` | Zero nights with `money_mismatch` discrepancies | `reconcile_bookings()` |
| `no_missing_in_livery` | Zero nights with `missing_in_livery` discrepancies | `reconcile_bookings()` |
| `penny_exact` | EUR total on GA side == EUR total on Livery side; same for NGN | Sum of `quoted_minor` per currency bucket |

**NO-GO overrides (any one blocks cutover):**

1. `export_completeness` = FAIL — unmigratable rows exist.
2. `no_money_mismatch` = FAIL — money drift means the adapter or the export is
wrong. Investigate before proceeding.
3. `no_missing_in_livery` = FAIL two nights running — ingest gap. Re-run delta
import, escalate.
4. `clean_nights` < required — extend parallel run. Do NOT lower the threshold.

---

## 4. Runbook Flow — D-14 → D+7

This is the ordered timeline for one tenant. Every step references the real
function or command.

### Phase 0 — Preconditions (D-14 and earlier)

- [ ] Tenant site provisioned:
  ```bash
  bash scripts/new-tenant.sh acme_lisboa PT ops@acme.example
  ```
- [ ] GA export CSV received and stored read-only (`/backups/ga-exports/`)
- [ ] `livery_farm_in_customer`, `livery_farm_in_item`, `livery_extra_items`
set in site config (Frappe Settings → LiveryOS)
- [ ] Outbox drain verified: one test event published, `GET
/api/ops/outbox/stats` shows `processed >= 1`
- [ ] Dual-currency ledger confirmed: EUR and NGN charts of accounts exist,
never shared

### Phase 1 — Export completeness (D-14)

- [ ] Run `export_completeness(rows)` — verdict PASS or PASS_WITH_GAPS
- [ ] Every FAIL check resolved: either fix the export or add alias in
`GA_CSV_COLUMNS`
- [ ] File checksum recorded: `rows_checksum(rows)` — the batch provenance
anchor

### Phase 2 — Rehearsal & sign-off (D-7)

- [ ] `run_rehearsal(full, delta, tenant)` on the REAL export → verdict GO
- [ ] `render_cutover_report(result)` attached to tenant sign-off ticket
- [ ] Tenant decision-maker signs the report (this is the GO/NO-GO artifact)
- [ ] Quarantined rows dispositioned one by one — fix & re-import, or
documented as excluded
- [ ] `generate_runbook(tenant, rehearsal=result)` (`livery_core.migration.runbook`) printed and stored in
`evidence/tenant-{slug}/`

### Phase 3 — Freeze & final delta (D-1)

- [ ] 18:00 tenant-local: GA booking entry frozen (read-only notice to
dispatchers)
- [ ] Final GA export taken
- [ ] `stage_import(delta_rows, seen_hashes=…)` — confirm `new + changed`
matches the day's expected activity
- [ ] `delta_summary(batches)` shows no unexplained changed rows (money drift
on historical rows = stop, investigate)

### Phase 3b — Load staged bookings into ERPNext (D-1, after final delta)

Staging is not the end state — `load_batch()` materializes every staged
reservation as a real Livery Ride (+ draft Sales Order for priced rows),
walking each ride to its GA status through the legal transition graph:

```bash
python3 scripts/ga_migrate.py ga_final_export.csv acme_lisboa EUR LIV-SVC-001
# or on bench:
bench --site acme-lisboa execute livery_core.migration.cli:main \
  --kwargs '{"csv": "ga_final_export.csv", "tenant": "acme_lisboa",
             "tenant_currency": "EUR", "service_item": "LIV-SVC-001"}'
```

- [ ] `load.created + load.skipped_existing == batch.imported` — every
staged row accounted for
- [ ] `load.clean == true` — any `errors[]` row is investigated (currency
mismatch = wrong tenant mapping, never a conversion)
- [ ] Spot-check 5 rides in the desk: status matches GA, `quoted_minor`
matches the export to the penny, `direction == "migration"`
- [ ] Re-run `ga_migrate.py` — must produce `created: 0` (idempotent)

### Phase 4 — Cutover (D0, 02:00–04:00 tenant-local)

- [ ] Booking channels (widget, corporate API, CE farm-in seam) pointed at
LiveryOS
- [ ] First native booking created in LiveryOS — verify it appears as
`missing_in_ga` (expected) in tonight's reconcile
- [ ] Driver PWA live for all chauffeurs
- [ ] GA kept READ-ONLY for the whole parallel run

### Phase 5 — Parallel run (D0 → D+6)

Every night, automated reconcile runs. A night is **clean** when there are no
`missing_in_livery`, `money_mismatch`, or `status_mismatch` discrepancies.

| Night | Date | Clean? | Signed by | Notes |
|-------|------|--------|-----------|-------|
| 0 | D0 | ☐ | | First native bookings expected as `missing_in_ga` |
| 1 | D+1 | ☐ | | |
| 2 | D+2 | ☐ | | |
| 3 | D+3 | ☐ | | |
| 4 | D+4 | ☐ | | |
| 5 | D+5 | ☐ | | |
| 6 | D+6 | ☐ | | Last night required for GO |

**Automated nightly command (bench console or scheduler):**

```python
from livery_core.migration.reconcile import reconcile_bookings, cutover_gate
# ga_side = today's GA export (read-only)
# livery_side = all canonical bookings in LiveryOS
report = reconcile_bookings(ga_side, livery_side, tenant, today)
gate = cutover_gate(reports_so_far + [report], required_clean_nights=7)
print(gate["go"], gate["clean_nights"], gate["blocking"])
```

### Phase 6 — Rollback triggers (any one = execute rollback)

| Trigger | Detection | Action |
|---------|-----------|--------|
| `money_mismatch` on ANY night | `reconcile_bookings()` report | Freeze cutover. Audit the row. Do NOT proceed until explained. |
| `missing_in_livery` > 0 two nights running | `reconcile_bookings()` report | Re-run delta import. Escalate to migration lead. |
| Outbox `dead_lettered > 0` | `GET /api/ops/outbox/stats` | Webhook path broken. Bookings are safe (durable store) but CE projection is stale. |
| Dispatch board down > 30 min during operating hours | Monitoring alert | Full rollback: re-point channels to GA (still read-only live), re-import GA's next-day export. |

**Full rollback procedure:**
1. Re-point booking channels to GA (GA was kept read-only — no data lost).
2. Re-import GA's own next-day export via `stage_import()`.
3. Fix root cause in LiveryOS.
4. Re-run the entire D-14 → D+7 flow from Phase 1.

### Phase 7 — Verdict & decommission (D+7)

- [ ] Last 7 nights all clean → `cutover_gate()` returns `{"go": True}`
- [ ] GA export pulled one final time for archive
- [ ] GA subscription cancelled; tenant fully on LiveryOS+ERPNext
- [ ] Weekly affiliate statements confirmed generating
(`affiliate.statement_ready` events flowing)
- [ ] Post-mortem filed: quarantined rows cleared, reconciliation log archived

---

## 5. Dual-Currency Rules (EUR / NGN)

These rules are hard invariants, not configurable per tenant.

1. **Never blended.** EUR bookings and NGN bookings are separate ledgers,
separate payout batches, separate affiliate statements. A statement covering
both currencies shows both, separately, forever.
2. **Never converted.** The system does not auto-convert EUR → NGN or vice
versa. A mismatch (e.g. Stripe asked for NGN) raises `PayoutError` or
`StatementError`.
3. **Per-currency penny exact.** In `run_scale_rehearsal`, the assertion is:
   ```python
   ga_total = sum(b.quoted_minor for b in ga_side if b.currency == "EUR")
   livery_total = sum(b.quoted_minor for b in livery_side if b.currency == "EUR")
   assert ga_total == livery_total
   ```
   Same for NGN. Rounding or blending would fail this assertion.
4. **Payout batches per (driver, currency).** `build_batches()`
(`livery_core.funds.payouts`) groups by `(driver_id, currency)`; a driver with
earnings in both currencies gets two batches. Bench wrapper:
`livery_core.api.payout_api`.
5. **Statement buckets per currency.** `build_statement()` produces one
`CurrencyBucket` per currency; `render_markdown()` prints them as separate
sections.

---

## 6. Post-Cutover Weekly Statements

After cutover, affiliate settlements run on a weekly cadence.

### Manual generation (one partner, one period)

```python
from livery_core.api.statement_api import generate_statement

stmt = generate_statement(
    partner_ref="partner_acme_01",
    tenant="acme_lisboa",
    period_start="2026-12-01T00:00:00+00:00",
    period_end="2026-12-07T23:59:59+00:00",
)
print(stmt["statement_id"], stmt["line_count"], stmt["nets"])
print(stmt["markdown"])   # human-readable, idempotent
```

### Automated weekly run (scheduler)

```python
from livery_core.api.statement_api import weekly_statements

weekly_statements()   # emits affiliate.statement_ready events onto outbox
```

**Honest env-blocked note:** `weekly_statements()` requires a real Frappe
bench (`frappe` module importable) with `Livery Farm Settlement` DocType
populated. In CI it runs against `fake_frappe`; on production it runs via
`hooks.py` weekly scheduler. The event outbox (`frappe_outbox.emit`) needs a
live Centrifugo + webhook subscriber to actually deliver the statement — the
scheduler only generates and queues it.

### Statement verification checklist

- [ ] `line_count` matches the number of settlements in the period
- [ ] `nets` shows the correct currency bucket(s) — EUR only for PT tenants,
NGN only for NG tenants, or both if the partner crosses markets
- [ ] `statement_id` is deterministic: same window + same rows = same ID
(regenerate to verify)
- [ ] `unpriced_lines` is empty or documented (per-booking-quote partners)

---

## 7. Sign-off

Before the tenant is declared "live and stable", the following must be signed
by the migration lead and the tenant decision-maker.

| Item | Evidence | Sign-off |
|------|----------|----------|
| Export completeness | `export_completeness()` scorecard | |
| Rehearsal verdict | `run_rehearsal()` result + `render_cutover_report()` (`livery_core.migration.report`) | |
| 7 clean nights | `cutover_gate()` output | |
| Currency segregation | `penny_exact` assertion passed (EUR and NGN) | |
| First weekly statement | `generate_statement()` markdown + `nets` | |
| Rollback tested | Documented rollback procedure executed once in rehearsal | |

File all evidence under `evidence/tenant-{slug}/cutover/`.

---

_This playbook is generated from the same modules it describes. If a function
name or path changes, the structural tests in `tests/test_phase_az.py` will
fail — keeping the playbook honest._
