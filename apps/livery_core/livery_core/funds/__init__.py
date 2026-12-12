"""Funds — the flow of money, engineered so it cannot silently go wrong.

Layers:
- tigerbeetle: double-entry ledger adapter (transport-injected, never faked)
- saga:        payment saga state machine with compensation at every step
- reconciliation: ledger vs provider statement diff — reports, NEVER
               auto-corrects money
- idempotency: exactly-once semantics for every command that moves money

Middleware wiring (durable execution in production):
- Temporal:    each saga instance = one durable workflow; a crashed worker
               resumes mid-saga, never restarts it
- Kafka:       funds.commands / funds.settlements / funds.events topics
               (see infra/k8s/autoscaling.yaml — workers scale on lag)
- Redis:       idempotency markers (SET NX PX) at every ingress
- TigerBeetle: the ledger of record; LinkedTransfers make multi-leg
               money movement atomic — either every leg posts or none
- Fluvio:      evaluated and NOT adopted — Kafka already covers the
               streaming surface; a second streaming system is an
               operational liability, not redundancy (see
               docs/FUNDS_FLOW.md)
"""

from .tigerbeetle import (Account, LedgerAdapter, LedgerError,
                          NotWiredLedgerError, Transfer, account_id_for,
                          linked_transfers, transfer_id_for)
from .tb_transport import (TransportConfigError, tb_addresses,
                           tb_cluster_id, build_production_transport,
                           bootstrap_platform_accounts)
from .saga import (PaymentSaga, SagaContext, SagaError, SagaState,
                   SAGA_STEPS)
from .reconciliation import (Reconciler, Discrepancy, Statement,
                             ReconciliationError)
from .idempotency import IdempotencyGuard, IdempotencyError
from .instant_payouts import (
    FeeConfig,
    InstantPayout,
    InstantPayoutError,
    LimitConfig,
    assert_instant_transition,
    batch_adjustment_for_instant,
    compensate_failed,
    compute_eligible,
    process_instant_payout,
    request_instant_payout,
)
from .fraud_gate import (
    FraudDecision,
    FraudGate,
    FraudGateError,
)

__all__ = [
    "Account", "LedgerAdapter", "LedgerError", "NotWiredLedgerError",
    "Transfer", "account_id_for", "linked_transfers", "transfer_id_for",
    "TransportConfigError", "tb_addresses", "tb_cluster_id",
    "build_production_transport", "bootstrap_platform_accounts",
    "PaymentSaga", "SagaContext", "SagaError", "SagaState", "SAGA_STEPS",
    "Reconciler", "Discrepancy", "Statement", "ReconciliationError",
    "IdempotencyGuard", "IdempotencyError",
    "FeeConfig", "InstantPayout", "InstantPayoutError", "LimitConfig",
    "assert_instant_transition", "batch_adjustment_for_instant",
    "compensate_failed", "compute_eligible", "process_instant_payout",
    "request_instant_payout",
    "FraudDecision", "FraudGate", "FraudGateError",
]
