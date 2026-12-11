# LiveryOS Validation Report — 2026-12-11

Evidence-based answers to the six audit questions. Test evidence:
357/357 tests green, CI green on every phase commit
(`92e9a5b0` onboarding/KYC/bridge, `c434095d` scale/Cilium, Phase W funds).

---

## Q1 — How robust and integrated is the onboarding workflow?

**Was: NOT robust** — `scripts/new-tenant.sh` contained a literal
`echo "TODO: create Keycloak realm..."` placeholder. **Now: implemented
end to end** (`apps/livery_core/livery_core/onboarding/`, 30 tests):

- 10-step pipeline: registry → site_provision → market_defaults →
  admin_user → keycloak_realm → payment_rails → telephony_pool →
  widget_keys → kyc_profile → go_live.
- **Idempotent resume**: DONE steps are skipped; a failed run resumes
  from the failed step.
- **Compensation**: reverse-order rollback via the COMPENSABLE map;
  compensation errors are collected and surfaced, never swallowed.
- **No fakes**: a step without a wired executor raises `NotWiredError`.
- **Preflight gate** (`preflight.py`): postgres/keycloak/payment_rails
  BLOCK go-live; telephony/metabase/jev degrade gracefully; a missing
  checker fails closed ("unverified is not working").
- **Stakeholders** (`stakeholders.py`): role/permission matrix, full
  lifecycle, driver activation gated on verified KYC, audit trail.
- **API/SDK** (`apikeys.py`): sha256-only key storage, fail-closed
  validation, 24h rotation grace, https-only SDK config, per-market
  currency fencing.
- **Dual-platform onboarding with concierge-engine** (`bridge/`):
  demand partners onboard as farm_in affiliates with revenue split;
  supply fleets as farm_out with quote-per-booking; scoped keys (no
  god-mode); Keycloak federation claims validated (issuer allowlist,
  role, org, exp, kid); tenant must be LIVE before partnering.

## Q2 — World-class KYC/KYB engine

**Implemented** (`apps/livery_core/livery_core/kyc/`, 26 tests):

- Pipeline: submitted → document_ocr → vlm_crosscheck → liveness
  (individuals) / → screening (businesses). Stage-per-subject-type is
  enforced (a business cannot be routed through liveness).
- **PaddleOCR primary, docling layout fallback, VLM crosscheck** — all
  transport-injected with engine provenance REQUIRED on every result.
  No engine wired → `NotConfiguredError` → manual review. Extraction is
  never fabricated.
- **Liveness**: 90s one-time challenges, consume-before-verify (replay
  structurally rejected), threshold banding pass/review/fail.
- **Deterministic checks in code**: PT NIPC mod-11 checksum, MRZ expiry
  (string-compare on yyMMdd), share-percentage bounds.
- **KYB fails closed**: no registry or sanctions source → manual review,
  never open. Sanctions hit → terminal fail.
- Manual decisions require a named reviewer + reason — "an anonymous
  override is not review."

## Q3 — Scaling for every individual and business in the country

**Implemented** (`scale/` + `infra/k8s/`, 29 tests):

- Token-bucket rate limiting per tier (telemetry 200 rps … onboarding
  2 rps), keyed per tenant+key — no noisy-neighbor starvation; denials
  carry retry_after.
- Autoscale policy engine: queue-depth (saga backlog) is the primary
  money-path signal; fast-up/slow-down with asymmetric cooldowns; floor
  = latency guardrail, ceiling = cost guardrail.
- HPA (web, CPU) + KEDA ScaledObjects (saga workers on Kafka lag of
  `funds.commands`/`funds.settlements`) in `infra/k8s/autoscaling.yaml`.
- Security: canonical OWASP header builder, CORS allowlists that reject
  wildcards, restricted pod-security namespace.

## Q4 — Would Cilium and eBPF add value?

**Yes — implemented** (`infra/k8s/cilium-*.yaml`, `hubble-values.yaml`):

- Value: kernel-level L3–L7 enforcement with sidecar-free observability
  (Hubble) — materially lower latency and ops burden than a service
  mesh, plus identity-based policy that survives pod churn.
- Zero-trust baseline: namespace-wide default-deny ingress AND egress;
  DNS-only exception; every needed flow explicitly re-opened.
- Battle-hardening invariants validated by `tests/test_infra_k8s.py`:
  no world ingress anywhere, saga workers have NO ingress (pull-based),
  datastores have NO egress, the partner edge structurally CANNOT reach
  postgres/tigerbeetle/redis.
- eBPF kube-proxy replacement, DSR load balancing, host firewall.

## Q5 — Fully implemented end to end, no stubs/placeholders/mocks?

**Yes at the engine level, with honest labeling of what is code vs.
environment.** Structural guarantees:

- Every external dependency is transport-injected; absence of a wiring
  raises `NotWiredError`/`NotConfiguredError`/`NotWiredLedgerError` —
  the code refuses to pretend rather than silently degrading.
- Engine provenance is required on every KYC result; fallback rules
  never auto-quote (Jev guardrail); reconciliation never auto-corrects.
- Environment-blocked items (NOT code gaps): bench Gate 1 against a
  real GA tenant, PSP sandbox credentials, GPU host for local VLM,
  cluster `kubectl apply` of the k8s manifests. Each is labeled at its
  boundary and fails closed until wired.
- The previous placeholder (`echo "TODO: create Keycloak realm..."`) is
  replaced by the onboarding workflow above.

## Q6 — Funds-flow automaticity and middleware

**Implemented** (`funds/` + `docs/FUNDS_FLOW.md`, 24 tests):

- **TigerBeetle** ledger of record: integer minor units only (floats
  raise), one ledger per currency, cross-currency chains refused,
  deterministic uuid5 transfer ids (retries are exactly-once), `linked`
  chains make capture atomic — every leg posts or none.
- **Payment saga** authorize → capture → settle → payout with
  compensation for every step: declined authorization moves nothing;
  capture rejection voids the authorization; settlement failure holds
  before payout; payout failure reverses the full capture chain (rider
  made whole); failed compensation → FAILED state that pages a human.
- **Temporal**: each saga is a durable workflow — crashed workers resume
  mid-step, never restart (wiring contract in `docs/FUNDS_FLOW.md`).
- **Kafka**: funds.commands / funds.settlements / funds.events; workers
  KEDA-scaled on lag — capacity follows money.
- **Redis**: `SET NX PX` idempotency at every money ingress — completed
  duplicates replay, in-flight duplicates conflict, explicit failures
  retry, keys expire.
- **Reconciliation** reports discrepancies in four categories and NEVER
  auto-corrects money.
- **Fluvio**: evaluated and not adopted — Kafka covers the streaming
  surface; a second system is liability, not redundancy. Revisit for
  edge/offline device ingestion.
