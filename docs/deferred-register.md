# Deferred-component register

Source of truth for components evaluated but not yet adopted in LiveryOS.
Each entry states why it is deferrable, what would trigger adoption, and its
current status. This register is the honest boundary between architectural
intent and running code. Components that graduate out of the register
(e.g. TigerBeetle, now ADOPTED) stay listed here for auditability with
their activation evidence.

| Component | Why deferrable | Pick up | Un-defer trigger | Status |
|---|---|---|---|---|
| Kafka | Outbox dispatcher is webhook-based; no streaming volume requiring Kafka | Phase 2+ | >500 GPS pings/sec fleet-wide, or first CE bridge event consumption requiring durable topic, or KEDA-scaled worker lag pain | DEFERRED |
| Temporal | In-process domain orchestration covers current volume; no multi-step money saga | Phase 2+ | First multi-step saga needing durable retries/compensation (payout, settlement batch); or CE payout-saga integration requiring Temporal worker in LO | DEFERRED |
| TigerBeetle | Ledger of record needed for production payment flows | Phase 2+ | — | **ADOPTED** (activated: compose service + `funds/tb_transport.py` production wiring + Cilium egress; see below) |
| OpenAppSec | WAF/bot defense not required at current volume; Cilium L4 + Keycloak auth sufficient | Phase 2+ | Public-facing edge under scraping/credential-stuffing attack, or SOC-2/governance questionnaire requiring WAF evidence | EVALUATED, NOT ADOPTED |
| Fluvio | Kafka already covers every streaming surface; second system adds ops liability without new capability | Phase 3+ | Edge/offline streaming (first-party device ingestion) becomes a requirement | EVALUATED, NOT ADOPTED (see docs/FUNDS_FLOW.md) |
| Permify | Zanzibar-style authz not required at current tenant/role count; Keycloak RBAC + row-level policies sufficient | Phase 3+ | >10 tenants with cross-tenant resource sharing, or fine-grained attribute-based access control (ABAC) mandate; then evaluate Permify or SpiceDB | ABSENT — no code, no compose, no policy |
| Neo4j | No graph-traversal queries in current product; relational + JSONB covers adjacency | Phase 4+ | First recommendation engine, fraud-ring detection, or knowledge-graph requirement requiring native graph queries | ABSENT — no code, no compose |

## What adopting each would require

### Kafka
- Add `kafka` service to `infra/docker-compose.yml` (KRaft single-node for dev; Strimzi/Confluent for K8s)
- Add `aiokafka` or `kafka-python` dependency to `apps/livery_core`
- Rewrite `adapters/outbox.py` dispatcher to publish to Kafka topics (`funds.commands`, `funds.settlements`, `funds.events`)
- Uncomment kafka egress in `infra/k8s/cilium-allow-web.yaml` and `cilium-allow-workers.yaml`
- Add Kafka to `allow-datastores` Cilium policy
- Wire KEDA `ScaledObject` to Kafka consumer-lag metrics (already declared in `autoscaling.yaml`)

### Temporal
- Add `temporal` + `temporal-ui` services to `infra/docker-compose.yml`
- Add `temporalio` SDK dependency
- Implement `workers/temporal_worker/` with payout-saga workflow/activities
- Uncomment temporal egress in `infra/k8s/cilium-allow-workers.yaml`

### TigerBeetle — ACTIVATED
Adopted as the ledger of record for the funds layer:
- `tigerbeetle` service added to `infra/docker-compose.yml`
  (`ghcr.io/tigerbeetle/tigerbeetle:0.16.40`, port 3000, `tb-data` volume)
- `apps/livery_core/livery_core/funds/tb_transport.py` builds the
  production transport over the official TigerBeetle Python client
  (lazy import; missing client or address raises `NotWiredLedgerError` —
  the funds layer degrades honestly, it never pretends money moved)
- Config via `LIVERY_TB_ADDRESSES` / `LIVERY_TB_CLUSTER_ID`
- `bootstrap_platform_accounts()` idempotently creates the canonical
  platform accounts on the cluster (exists-already is a no-op)
- Double-entry postings live in `funds/saga.py` via the existing
  `LedgerAdapter` — Postgres projections remain as the READ mirror;
  `funds/reconciliation.py` diffs ledger vs projection and REPORTS,
  it never auto-corrects money
- TigerBeetle egress enabled in `infra/k8s/cilium-allow-workers.yaml`
  (`allow-saga-workers`) and added to `allow-datastores` selector
- The official client is an optional dependency: unit tests inject a
  duck-typed client factory, so CI needs neither the client nor a
  running cluster

### OpenAppSec
- Deploy OpenAppSec as a sidecar or daemonset in front of the ingress controller
- Configure WAF rules + bot defense policies
- Add health-check endpoint to `scripts/serve_partner_api.py` for OpenAppSec probe
- Document in `docs/deployment/security.md`

### Permify
- Deploy Permify as a sidecar or standalone service
- Model tenant-scoped permissions as Permify schema
- Add Permify client to `apps/livery_core` middleware layer
- Gate: evaluate vs SpiceDB based on performance requirements when the trigger is hit

### Neo4j
- Deploy Neo4j community or enterprise
- Add `neo4j` Python driver dependency
- Model graph schema (clients, bookings, partners, locations as nodes)
- Gate: only if graph queries outperform relational + GIN indexes by an order of magnitude
