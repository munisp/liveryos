# GA-Tenant Pilot Plan — LiveryOS

Business and operations plan for the **founding-tenant pilot program**.
One or two friendly GroundAlliance tenants migrate to LiveryOS under
reduced terms, with free data migration, in exchange for co-development
feedback and a public case study (anonymised until the tenant agrees).

This plan builds on the per-tenant operational playbook
(`docs/migration/tenant-onboarding-playbook.md`) and the cutover runbook
(`docs/phase4/cutover-runbook.md`). Those documents describe **how** to
migrate one tenant; this document describes **which** tenant, **when**, and
**on what terms**.

Audience: CTO, COO, and the migration lead. Every command and file path is
real — copy-paste into a bench console or bash shell.

---

## 1. Pilot Goals & Success Metrics

| # | Goal | Metric | Owner | How measured |
|---|------|--------|-------|--------------|
| 1 | **Money integrity** | Zero `money_mismatch` discrepancies across all rehearsal + parallel-run nights | Migration lead | `reconcile_bookings()` nightly reports |
| 2 | **Booking-to-dispatch latency** | < 15 minutes from customer booking to driver assignment | Ops | Dispatch board timestamp audit |
| 3 | **Driver app adoption** | >= 80% of active chauffeurs use the driver PWA (`apps/driver_pwa/`) for status transitions within 7 days of cutover | Ops | `Livery Ride` `status` transition audit by `driver_id` |
| 4 | **Rehearsal confidence** | `run_rehearsal()` verdict **GO** on the tenant's real export before any live traffic | Migration lead | `render_cutover_report(result)` signed by tenant decision-maker |
| 5 | **Passenger notification delivery** | >= 95% of `booking.created` events reach the passenger on the primary channel (WhatsApp for NG, SMS for PT) | Telephony lead | `notification.status` = `delivered` in `Livery Notification` |
| 6 | **Corporate portal parity** | Corporate travellers can book, view statements, and manage rosters without calling dispatch | Product | `apps/corporate_portal/` functional test pass |
| 7 | **Pilot wrap in 6 weeks** | From first data export to D+7 hypercare sign-off | Program manager | `cutover_gate()` GO + D+7 sign-off checklist |

---

## 2. Tenant Selection Criteria

Pick **1–2 friendly GA tenants**, ideally:

| Criterion | Why | How we check |
|-----------|-----|------------|
| **Active GA subscriber** | They have real data to migrate and a GA contract to exit | `contract-review-checklist.md` row 1 — confirm renewal date and notice window |
| **Willing to co-develop** | Pilot is not white-glove handover; we need feedback on driver PWA UX, notification timing, statement clarity | Signed pilot letter of intent (not a full MSA); attend `scripts/demo_day.py` walkthrough |
| **Low dependency on GA add-ons** | GroundSpan / GroundXchange / Deem integrations add seam risk (see `integration-audit.md` §8) | Diligence email (`docs/phase0/ga-diligence-email.md`) — ask for add-on inventory |
| **One PT (EUR) and one NG (NGN) if possible** | Proves dual-currency ledger + PSP routing (Stripe PT, Paystack NG) in production | Market confirmed by tenant's primary billing currency |
| **<= 5,000 historical bookings** | Keeps `stage_import()` + `reconcile_bookings()` runtime well under the 30-second 25k benchmark | `run_scale_rehearsal(n_bookings=5000)` timing check |
| **English or Portuguese speaking ops team** | Our support docs and driver PWA are EN/PT today; NG rollout needs local language support in Phase BC | Language capability interview |
| **No pending GA disputes** | A tenant in a billing or data-ownership dispute with GA will block export delivery | Reference check with GA account manager (verbal, no written consent needed) |

**Exclusion criteria (hard no):**
- Tenant requires GA API access we do not have (`CsvExportSource` is the only proven path; `ApiSource` raises `NotConfigured`).
- Tenant's GA export uses European number format (`1.234,56`) and refuses US format — quarantine rate will be unsustainable.
- Tenant has > 10 affiliate farm-out partners — re-keying partner terms into `affiliate_partners` exceeds pilot scope.

---

## 3. Phased Timeline

### Week 0 — Data export & Gate 1

| Day | Activity | Artifact | Real command |
|-----|----------|----------|--------------|
| D-14 | Tenant delivers GA CSV export | `/backups/ga-exports/{tenant}/{date}.csv` | Tenant schedules export from GA admin panel |
| D-14 | Completeness check | `scorecard` | `export_completeness(rows)` |
| D-14 | Site provision | Tenant bench site live | `bash scripts/new-tenant.sh {slug} {PT\|NG} ops@{tenant}.example` |
| D-10 | First full import rehearsal | `batch1`, `records1` | `stage_import(rows, tenant="{slug}", source_name="pilot-gate1")` |
| D-7 | Delta rehearsal | `batch3` with `new + changed > 0` | Build delta with `synthetic_ga_rows` drift pattern (see playbook §2d) |
| D-7 | Scale rehearsal | Timing report | `run_scale_rehearsal(n_bookings=5000, seed=42, tenant="{slug}")` |
| D-7 | **Gate 1 sign-off** | Signed `render_cutover_report(result)` | Tenant decision-maker + migration lead |

### Week 1–2 — Shadow mode parallel run

Both systems live. GA remains the **system of record** for bookings.
LiveryOS ingests every GA export nightly and runs `reconcile_bookings()`.

| Day | Activity | Pass criterion |
|-----|----------|----------------|
| D-6 → D-2 | Nightly reconcile (5 nights) | All nights clean: zero `missing_in_livery`, zero `money_mismatch`, zero `status_mismatch` |
| D-6 → D-2 | Staff training | Dispatchers trained on LiveryOS dispatch board; chauffeurs trained on driver PWA |
| D-5 | Booking widget smoke test | `apps/booking_widget/` mounts on tenant's test page, quote returns correct currency |
| D-5 | Corporate portal smoke test | `apps/corporate_portal/` login → account view → roster loads |
| D-4 | Notification channel test | `compose_for_event()` → `route_via_chatwoot()` → message accepted for one real passenger number |
| D-3 | Driver PWA on one vehicle | One chauffeur uses driver PWA for real rides; ops shadows |
| D-2 | Re-capture campaign check | >= 50% of regular passengers have re-captured card on file (Stripe/Paystack) |

### Week 3 — Cutover D-day

| Time (tenant-local) | Activity | Command / Check |
|---------------------|----------|-----------------|
| D-1 18:00 | GA booking entry frozen | Read-only notice to dispatchers; last GA export taken |
| D-1 20:00 | Final delta import | `stage_import(delta_rows, seen_hashes=…)` — `new + changed` matches day's activity |
| D-1 22:00 | Final reconcile | `reconcile_bookings()` clean required before proceeding |
| D0 02:00 | Booking channels switched | Widget, corporate API, CE farm-in seam pointed at LiveryOS |
| D0 02:30 | First native booking | Create one test booking; verify it appears as `missing_in_ga` (expected) |
| D0 03:00 | Driver PWA live for all | All chauffeurs log in; dispatch board shows green |
| D0 04:00 | GA set read-only | GA admin panel → read-only mode (or policy freeze if read-only unavailable) |

### Week 4 — Hypercare D+1 → D+7

| Night | Check | Automated command |
|-------|-------|-------------------|
| D0 | First live reconcile | `reconcile_bookings(ga_side, livery_side, tenant, today)` |
| D+1 → D+6 | Daily reconcile streak | `cutover_gate(reports_so_far + [report], required_clean_nights=7)` |
| D+7 | **Hypercare sign-off** | `cutover_gate()` returns `{"go": True}`; all evidence filed under `evidence/tenant-{slug}/cutover/` |

---

## 4. What We Run vs What the Tenant Runs

### LiveryOS runs (our infrastructure)

| Service | What we provide | Env-blocked prerequisite |
|---------|-----------------|--------------------------|
| Bench / ERPNext site | Hosting, backups, `bench --site … migrate` | Real ERPNext bench with `Livery Ride` DocType installed |
| Dispatch board | Real-time map, driver status, assignment | Traccar host; Centrifugo + `livery_centrifugo_url` + `livery_centrifugo_api_key` |
| Passenger PWA | `apps/passenger_pwa/` — track ride, view receipt | HTTPS origin + service worker registration |
| Driver PWA | `apps/driver_pwa/` — status transitions, extras capture, offline queue | HTTPS origin + service worker registration |
| Corporate portal | `apps/corporate_portal/` — booking, roster, statements | HTTPS origin |
| Booking widget | `apps/booking_widget/` — embeddable quote + book | Widget key provisioned server-side |
| WhatsApp notifications | Outbound templates + inbound webhook | Meta Business app secret + `whatsapp_phone_number_id` + `whatsapp_access_token` |
| Payment capture | Stripe (EUR) / Paystack (NGN) authorize→capture→settle | Stripe secret key + Paystack secret key |
| Weekly affiliate statements | `weekly_statements()` → outbox → email | Live Centrifugo + webhook subscriber for delivery |
| CE farm_in / webhooks | `sync_farm_in_booking()` + HMAC-signed outbox | `livery_farm_in_customer/item` site config + `livery_ce_webhook_url/secret` |
| Keycloak federation | OIDC broker for CE ↔ LiveryOS auth | `docker-compose.keycloak-pair.yml` up + realm import |

### Tenant runs (their responsibility)

| Service | What tenant provides | Why it can't be ours |
|---------|---------------------|----------------------|
| GA CSV export | Scheduled export from GA admin panel | We have no API access to GA (`ApiSource` raises `NotConfigured`) |
| GA read-only access | Admin credentials kept live until D+30 | Rollback requires immediate re-enablement |
| Chauffeur smartphones | iOS/Android with browser for driver PWA | BYOD; we do not supply hardware |
| Corporate traveller contact data | Passenger phone numbers for WhatsApp/SMS | Privacy / GDPR — tenant is controller |
| PO numbers & cost centres | Verified row-by-row against GA export | Business policy, not technical config |
| Driver documents (compliance) | Scans or machine-readable expiry dates | Regulatory requirement; we store dates only |

---

## 5. Risk Register & Rollback Triggers

These are the real rollback triggers from `docs/phase4/cutover-runbook.md`,
mapped to pilot-specific response times.

| # | Risk | Trigger (any one) | Impact | Mitigation | Response time |
|---|------|-------------------|--------|------------|---------------|
| 1 | **Money drift** | `money_mismatch` on ANY night of parallel run or hypercare | Tenant loses trust in billing integrity | `reconcile_bookings()` with `money_tolerance_minor=0` (exact match); nightly audit | **Immediate freeze** — stop all new bookings, audit the row, do NOT proceed until explained |
| 2 | **Ingest gap** | `missing_in_livery` > 0 two nights running | Bookings exist in GA but not in LiveryOS | Delta import re-run with `seen_hashes` verified | Re-run `stage_import()` within 4 hours; escalate to migration lead if second re-run fails |
| 3 | **Dispatch board down** | Cannot place rides for > 30 min during operating hours | Operations halt; revenue at risk | GA kept read-only live on second screen | **Full rollback**: re-point channels to GA, re-import GA's next-day export, fix root cause |
| 4 | **Outbox dead-letter** | `GET /api/ops/outbox/stats` shows `dead_lettered > 0` | CE projection stale; affiliate statements not delivered | Exponential backoff + loud alerting | Fix webhook path within 2 hours; re-drive dead letters manually if needed |
| 5 | **Payment capture failure** | > 20% payment capture failure in first 48h | Cash-flow risk; passenger complaints | Stripe/Paystack dashboard monitoring; fallback to pay-by-link | Rollback if > 20% persists after 24h; investigate PSP credentials |
| 6 | **Rate engine divergence** | Quotes diverge > 5% from GA on >= 10% of sampled bookings | Passenger price confusion; revenue leakage | `parity_replay()` gate (see cutover runbook) | STOP cutover; fix rate cards, replay until >= 95% gate-rate parity |
| 7 | **Driver PWA rejection** | < 50% driver adoption by D+3 | Dispatch relies on phone/radio; status transitions missed | Chauffeur training + shadow rides | Extend hypercare by 7 days; one-on-one support for holdouts |
| 8 | **Meta / WhatsApp block** | WhatsApp Business account suspended or template rejected | Passenger notifications fail; fallback to SMS | `default_channel_policy` falls back to SMS/email | Switch primary channel to SMS within 1 hour; escalate Meta appeal |

**Full rollback procedure (same as playbook):**
1. Re-point booking channels to GA (GA was kept read-only — no data lost).
2. Re-import GA's own next-day export via `stage_import()`.
3. Fix root cause in LiveryOS.
4. Re-run the entire D-14 → D+7 flow from Phase 1.

---

## 6. Pricing for Pilot — Founding-Tenant Terms

These terms are consistent with the public pricing page (`apps/pricing_page/`)
and are **operator-editable** per tenant. The pilot gets a founding-tenant
discount in exchange for the co-development commitment.

### PT market (EUR)

| Tier | Normal price | Pilot price | What is included |
|------|-------------|-------------|------------------|
| **Per-booking commission** | 12% of quoted fare | **8%** | Passenger app, driver app, dispatch board, WhatsApp/SMS notifications, booking widget |
| **Flat monthly SaaS** | EUR 499.00 / month | **EUR 299.00 / month** | Unlimited bookings; all per-booking features; corporate portal; weekly affiliate statements |
| **Enterprise / white-label** | Custom (from EUR 1,499 / month) | **Custom — 25% off first 12 months** | All SaaS features + white-label passenger app + dedicated support + SLA |

### NG market (NGN)

| Tier | Normal price | Pilot price | What is included |
|------|-------------|-------------|------------------|
| **Per-booking commission** | 12% of quoted fare | **8%** | Same as PT — passenger app, driver app, dispatch board, WhatsApp notifications, booking widget |
| **Flat monthly SaaS** | NGN 250,000.00 / month | **NGN 150,000.00 / month** | Unlimited bookings; all per-booking features; corporate portal; weekly affiliate statements |
| **Enterprise / white-label** | Custom (from NGN 750,000 / month) | **Custom — 25% off first 12 months** | Same as PT — white-label + dedicated support + SLA |

### Migration-from-GA service

| Service | Normal price | Pilot price |
|---------|-------------|-------------|
| Historical data export + import | EUR 1,500.00 / NGN 750,000.00 one-time | **Free** (pilot benefit) |
| Rate-card re-keying + parity replay | EUR 800.00 / NGN 400,000.00 one-time | **Free** (pilot benefit) |
| Staff training (2 sessions) | EUR 500.00 / NGN 250,000.00 one-time | **Free** (pilot benefit) |
| Hypercare (D+1 to D+7) | EUR 1,200.00 / NGN 600,000.00 one-time | **Free** (pilot benefit) |

**Honest notes:**
- PSP fees (Stripe ~1.5% + EUR 0.25; Paystack ~1.5% + NGN 100) are **on top** of our commission/SaaS fee and go directly to the PSP. We do not markup PSP fees.
- Commission is calculated on the **quoted** fare (minor units, pre-extras). Driver extras (tolls, parking, waiting) are settled separately via `driver_capture_extra()` and are not subject to commission.
- Currency is **never blended or converted**. A PT tenant with one NGN booking gets two separate ledger entries; a NG tenant with one EUR booking gets two separate ledger entries. `CurrencyFenceError` is raised if Stripe is asked for NGN or Paystack for EUR.
- Pilot pricing is locked for **12 months** from cutover date. After month 12, tenant moves to standard pricing or negotiates a new MSA.
- The tenant can switch from commission to SaaS (or vice versa) once per quarter with 30 days' notice.

---

## 7. Sign-Off Criteria

Before a pilot tenant is declared "live and stable", the following must be
signed by the migration lead, the tenant decision-maker, and the product lead.

| # | Item | Evidence | Location |
|---|------|----------|----------|
| 1 | Export completeness | `export_completeness()` scorecard with `verdict` = PASS or PASS_WITH_GAPS | `evidence/tenant-{slug}/cutover/export-completeness.json` |
| 2 | Rehearsal verdict | `run_rehearsal()` result + `render_cutover_report(result)` | `evidence/tenant-{slug}/cutover/rehearsal-report.md` |
| 3 | 7 clean nights | `cutover_gate()` output with `{"go": True}` | `evidence/tenant-{slug}/cutover/gate.json` |
| 4 | Currency segregation | `penny_exact` assertion passed for EUR and NGN separately | Logged in rehearsal report |
| 5 | First weekly statement | `generate_statement()` markdown + `nets` showing correct currency bucket(s) | `evidence/tenant-{slug}/cutover/first-statement.md` |
| 6 | Rollback tested | Documented rollback procedure executed once in rehearsal | `evidence/tenant-{slug}/cutover/rollback-test.md` |
| 7 | Pilot feedback | Written feedback on driver PWA, corporate portal, and notification clarity | `evidence/tenant-{slug}/pilot/feedback.md` |
| 8 | Case-study consent | Tenant agrees to anonymised case study (optional, revocable) | `evidence/tenant-{slug}/pilot/case-study-consent.pdf` |

---

## 8. Honest Env-Blocked Prerequisites

These are the live credentials and external approvals that must be in place
before cutover. See `docs/integration-audit.md` for the full register.

| Prerequisite | Blocks what | Unblocks with | Status check |
|--------------|-------------|---------------|--------------|
| **PSP credentials** | Payment capture, payout batches | Stripe secret key (PT) + Paystack secret key (NG) | `GatewayResult` test transaction in sandbox |
| **Meta Business approval** | WhatsApp Cloud API outbound + inbound webhooks | `whatsapp_access_token` + `whatsapp_phone_number_id` + `whatsapp_app_secret` + `whatsapp_verify_token` | Send one test template; verify `message_id` returned |
| **Keycloak pair** | CE ↔ LiveryOS OIDC federation | `docker-compose.keycloak-pair.yml` up + realm JSONs imported | `JwksVerifier` can fetch JWKS from both realms |
| **CE webhook endpoint** | Outbox event delivery to CE | `livery_ce_webhook_url` + `livery_webhook_secret` in site config | `GET /webhooks/liveryos/stats` shows `processed >= 1` |
| **Farm-in customer + item** | CE booking sync | `livery_farm_in_customer` + `livery_farm_in_item` site config pointing to real ERPNext masters | `sync_farm_in_booking()` returns `created=True` on test booking |
| **Traccar + Centrifugo** | Real-time dispatch map | Traccar host; `livery_centrifugo_url` + `livery_centrifugo_api_key` | `handle_webhook()` accepts test position; map shows pin |
| **ERPNext bench migrated** | All DocTypes | `bench --site <site> migrate` | `frappe.get_doc("Livery Ride", …)` succeeds |
| **GA export in hand** | Everything | Tenant schedules export from GA admin panel | `CsvExportSource().import_rows(rows)` returns bookings |

**If any prerequisite above is missing, the pilot is NO-GO.**
We do not proceed with partial credentials, fake sandboxes, or "we'll configure
it later". The `NotConfiguredError` / `NotConfigured` / `SyncNotConfigured`
exceptions in the codebase are fail-closed by design.

---

_This pilot plan references the same modules the playbook describes.
If a function name or path changes, the structural tests in
`tests/test_phase_bb.py` will fail — keeping the plan honest._
