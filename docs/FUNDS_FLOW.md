# Funds Flow — Middleware Wiring and Automaticity

How money moves through LiveryOS, and which middleware guarantees what.
The domain state machines live in `apps/livery_core/livery_core/funds/`
and are framework-free; this document is the production wiring contract.

## The pipeline

```
booking confirmed
  → Temporal workflow `payment-saga:{saga_id}` started (durable)
  → step authorize: PSP card hold            [idempotency: Redis SET NX PX]
  → step capture:   TigerBeetle linked chain (rider → operator + platform)
                    published to Kafka topic `funds.commands`
  → step settle:    PSP settlement webhook → Kafka `funds.settlements`
                    → saga resumes, confirms
  → step payout:    PSP payout to operator bank
  → Temporal workflow completes → Kafka `funds.events` (invoice.paid)
```

## What each middleware guarantees

| Middleware | Role | Guarantee |
|---|---|---|
| **Temporal** | Durable saga execution | A crashed worker RESUMES the saga mid-step from persisted history — it never restarts it. Long-running settlement waits (days) survive deploys. |
| **TigerBeetle** | Ledger of record | Double-entry, integer minor units. `linked` chains make multi-leg capture atomic: every leg posts or none does. Deterministic transfer ids (uuid5 of saga+step+leg) make retries exactly-once. |
| **Kafka** | Command/event backbone | `funds.commands` (capture/payout commands), `funds.settlements` (PSP webhooks), `funds.events` (business events consumed by CE bridge and invoicing). Saga workers are KEDA-scaled on consumer lag — a growing lag means money is waiting, so capacity follows money automatically. |
| **Redis** | Idempotency + hot state | `SET key token NX PX 86400` at every money-command ingress (webhook, retry, duplicate submit). Concurrent duplicates get a conflict, completed duplicates replay the stored result. |
| **PostgreSQL** | Read models + audit | Projections of saga state for dashboards; the ledger of record is TigerBeetle, not SQL. |

## Reconciliation (daily + per settlement batch)

`funds/reconciliation.py` diffs the PSP settlement report against the
ledger. It **reports, never auto-corrects**. Every discrepancy is a
human-reviewed event with evidence. Categories: missing_in_ledger,
missing_in_psp, amount_mismatch, currency_mismatch.

## Failure semantics (confidence protection)

| Failure | Automatic behavior |
|---|---|
| PSP authorize declined | Saga → FAILED, nothing moved, rider informed |
| Capture chain rejected | TigerBeetle atomicity: NO leg posted; saga compensates authorization void |
| Settlement not confirmed | Saga stays CAPTURED, payout never attempted; retried by Temporal schedule |
| Payout failed | Money stays in operator_receivable; Temporal retries with backoff; ops alerted |
| Compensation itself fails | Saga → FAILED + compensation_errors — this PAGES a human; a stuck-compensation saga blocks tenant closeout until resolved |

## Fluvio — evaluated, not adopted

Fluvio (Rust streaming) is technically attractive (WASM smart modules,
lower footprint), but Kafka already covers every streaming surface in
this platform, the KEDA/Kafka scaler ecosystem is mature, and running a
second streaming system adds operational liability without adding a
capability. Decision: **Kafka only**. Revisit if edge/offline streaming
(first-party device ingestion) becomes a requirement — that is Fluvio's
strongest case.

## Currency fencing

Money is integer minor units end-to-end. EUR ledger id 1, NGN ledger id 2.
Cross-ledger (cross-currency) transfers are refused by the adapter —
currencies are never converted or blended inside the funds path.
