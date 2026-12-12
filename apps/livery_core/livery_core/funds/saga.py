"""Payment saga — authorize -> capture -> settle -> payout.

The flow of funds for one ride:

    rider card (PSP hold)
        -> capture:   rider_payable -> operator_receivable (fare)
                                   -> platform_revenue     (commission)
        -> settle:    PSP batch settles, ledger balances confirmed
        -> payout:    operator_receivable -> operator bank (PSP payout)

Every step has a compensation. A failure at ANY point rolls the money
back through the reverse path — a rider is never charged for a ride
that did not complete, and an operator is never paid for money the
platform did not capture. Confidence-destroying outcomes (charged but
no ride; paid but no capture) are made structurally impossible.

Durable execution: in production each saga instance is a Temporal
workflow (see docs/FUNDS_FLOW.md) — a crashed worker resumes the saga
mid-step, it does not restart it. This module is the deterministic
state machine that the workflow executes.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .tigerbeetle import (ACCOUNTS, LedgerAdapter, account_id_for,
                          linked_transfers)


class SagaError(RuntimeError):
    pass


class SagaState:
    NEW = "new"
    AUTHORIZED = "authorized"
    CAPTURED = "captured"
    SETTLED = "settled"
    PAID_OUT = "paid_out"
    COMPENSATING = "compensating"
    COMPENSATED = "compensated"
    FAILED = "failed"             # compensation also failed — PAGE a human


SAGA_STEPS = ("authorize", "capture", "settle", "payout")

# What undoes each step (reverse-order rollback).
COMPENSATIONS = {
    "payout": "reverse_payout",
    "settle": "none",             # settle is a confirmation, not a movement
    "capture": "void_capture",    # refund rider in full
    "authorize": "void_authorization",
}


@dataclass(frozen=True)
class SagaContext:
    saga_id: str
    booking_id: str
    tenant: str
    currency: str                 # EUR or NGN — validated by ledger layer
    fare_minor: int
    commission_minor: int

    def __post_init__(self):
        if self.commission_minor < 0 or self.fare_minor <= 0:
            raise SagaError("fare must be positive, commission non-negative")
        if self.commission_minor > self.fare_minor:
            raise SagaError("commission cannot exceed fare — that pays "
                            "the operator a negative ride")


class PaymentSaga:
    """Deterministic saga state machine over an injected ledger + PSP.

    psp = {"authorize": fn, "void": fn, "payout": fn} — transport-injected
    payment provider calls. A step without a handler raises SagaError;
    money is never faked.
    """

    def __init__(self, ctx: SagaContext, *, ledger: LedgerAdapter,
                 psp: dict):
        self.ctx = ctx
        self._ledger = ledger
        self._psp = psp
        self.state = SagaState.NEW
        self.completed: list = []
        self.compensation_errors: list = []

    # ---- forward steps ----

    def authorize(self) -> str:
        self._require_state(SagaState.NEW)
        fn = self._psp.get("authorize")
        if fn is None:
            raise SagaError("no PSP authorize handler — refusing to "
                            "pretend a card hold exists")
        result = fn(self.ctx.booking_id, self.ctx.fare_minor,
                    self.ctx.currency)
        if not result.get("authorized"):
            self.state = SagaState.FAILED
            raise SagaError(f"authorization declined: "
                            f"{result.get('reason', 'no reason given')}")
        self._mark("authorize", SagaState.AUTHORIZED)
        return self.state

    def capture(self) -> str:
        self._require_state(SagaState.AUTHORIZED)
        acct = lambda name: account_id_for(ACCOUNTS[name],  # noqa: E731
                                           self.ctx.currency)
        legs = [(acct("rider_payable"), acct("operator_receivable"),
                 self.ctx.fare_minor - self.ctx.commission_minor)]
        if self.ctx.commission_minor > 0:
            legs.append((acct("rider_payable"),
                         acct("platform_revenue"),
                         self.ctx.commission_minor))
        chain = linked_transfers(self.ctx.saga_id, "capture",
                                 tuple(legs), self.ctx.currency)
        self._ledger.post_chain(chain)   # atomic: both legs or neither
        self._mark("capture", SagaState.CAPTURED)
        return self.state

    def settle(self) -> str:
        self._require_state(SagaState.CAPTURED)
        fn = self._psp.get("confirm_settlement")
        if fn is None:
            raise SagaError("no PSP settlement confirmation handler")
        result = fn(self.ctx.booking_id)
        if not result.get("settled"):
            raise SagaError("settlement not confirmed — do NOT pay out; "
                            "saga stays captured for retry")
        self._mark("settle", SagaState.SETTLED)
        return self.state

    def payout(self) -> str:
        self._require_state(SagaState.SETTLED)
        fn = self._psp.get("payout")
        if fn is None:
            raise SagaError("no PSP payout handler")
        amount = self.ctx.fare_minor - self.ctx.commission_minor
        result = fn(self.ctx.tenant, amount, self.ctx.currency)
        if not result.get("paid"):
            raise SagaError(f"payout failed: "
                            f"{result.get('reason', 'no reason given')} — "
                            f"money stays in operator_receivable, retry")
        self._mark("payout", SagaState.PAID_OUT)
        return self.state

    def run(self) -> str:
        for step in SAGA_STEPS:
            try:
                getattr(self, step)()
            except Exception:
                self.compensate()
                raise
        return self.state

    # ---- compensation ----

    def compensate(self) -> str:
        """Reverse completed steps, newest first. Compensation errors are
        collected AND the saga goes to FAILED — a failed compensation of
        money is a page-the-operator event, never a log line."""
        self.state = SagaState.COMPENSATING
        for step in reversed(self.completed):
            action = COMPENSATIONS[step]
            if action == "none":
                continue
            try:
                if action == "void_capture":
                    # Refund: exact reverse chain, deterministic ids.
                    acct = lambda name: account_id_for(  # noqa: E731
                        ACCOUNTS[name], self.ctx.currency)
                    legs = [(acct("operator_receivable"),
                             acct("rider_payable"),
                             self.ctx.fare_minor - self.ctx.commission_minor)]
                    if self.ctx.commission_minor > 0:
                        legs.append((acct("platform_revenue"),
                                     acct("rider_payable"),
                                     self.ctx.commission_minor))
                    chain = linked_transfers(self.ctx.saga_id,
                                             "void_capture",
                                             tuple(legs), self.ctx.currency)
                    self._ledger.post_chain(chain)
                    void = self._psp.get("void")
                    if void:
                        void(self.ctx.booking_id)
                elif action == "void_authorization":
                    void = self._psp.get("void")
                    if void:
                        void(self.ctx.booking_id)
                elif action == "reverse_payout":
                    fn = self._psp.get("reverse_payout")
                    if fn is None:
                        raise SagaError("no payout reversal handler — "
                                        "MANUAL recovery required")
                    fn(self.ctx.booking_id)
            except Exception as e:            # noqa: BLE001 — collect + fail
                self.compensation_errors.append(f"{step}: {e}")
        self.state = (SagaState.FAILED if self.compensation_errors
                      else SagaState.COMPENSATED)
        return self.state

    # ---- internals ----

    def _require_state(self, expected: str):
        if self.state != expected:
            raise SagaError(f"step out of order: state is "
                            f"{self.state!r}, expected {expected!r}")

    def _mark(self, step: str, state: str):
        self.completed.append(step)
        self.state = state
