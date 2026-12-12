"""LO fraud gate on PSP flows — mirror of CE's gate.

Score via ML scoring service (base_url env, injectable transport,
150ms timeout).  Honest ml_unavailable fail-open with audit:

- score >= 0.9   : HOLD  (block)
- 0.7 <= score < 0.9 : FLAG + outbox (allow but alert)
- score < 0.7    : PASS

Provenance recorded: score, model_version, shadow.  Shadow mode
never acts — it only records for model evaluation.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional

ML_TIMEOUT_SECONDS = 0.15
ML_SCORE_URL = "/v1/score"


class FraudGateError(RuntimeError):
    pass


@dataclass(frozen=True)
class FraudDecision:
    action: str          # "pass" | "hold" | "flag"
    score: Optional[float] = None
    model_version: str = ""
    shadow: bool = False
    reason: str = ""
    audited_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


Transport = Callable[[str, str, dict, dict, float], "tuple[int, dict]"]


def _ml_base_url() -> str:
    url = os.environ.get("LIVERY_ML_SCORING_URL", "")
    if not url:
        raise FraudGateError(
            "LIVERY_ML_SCORING_URL not set — fraud gate has no ML endpoint")
    return url.rstrip("/")


def _score_payload(ctx: dict) -> dict:
    return {
        "driver_id": ctx.get("driver_id", ""),
        "currency": ctx.get("currency", ""),
        "amount_minor": ctx.get("net_minor", 0),
        "payout_id": ctx.get("payout_id", ""),
        "intent_id": ctx.get("intent_id", ""),
        "transaction_type": ctx.get("transaction_type", "unknown"),
    }


def _threshold_action(score: float) -> str:
    if score >= 0.9:
        return "hold"
    if score >= 0.7:
        return "flag"
    return "pass"


class FraudGate:
    """Injectable fraud gate.  Transport-injected for testability.
    timeout_seconds defaults to 150ms (ML_TIMEOUT_SECONDS)."""

    def __init__(self, *, base_url: Optional[str] = None,
                 transport: Optional[Transport] = None,
                 timeout_seconds: float = ML_TIMEOUT_SECONDS,
                 shadow: bool = False):
        self._base = base_url or _ml_base_url()
        self._transport = transport
        self._timeout = timeout_seconds
        self._shadow = shadow

    def check(self, ctx: dict) -> FraudDecision:
        """Score a transaction and return a decision.  If ML is
        unavailable, fail-open (PASS) with audit record."""
        if self._transport is None:
            # No transport wired: fail-open with explicit audit
            return FraudDecision(
                action="pass",
                reason="ml_unavailable — no transport wired, fail-open",
                shadow=self._shadow)

        payload = _score_payload(ctx)
        try:
            status, body = self._transport(
                "POST", f"{self._base}{ML_SCORE_URL}",
                payload, {"Content-Type": "application/json"},
                self._timeout)
        except Exception as e:
            return FraudDecision(
                action="pass",
                reason=f"ml_unavailable — {type(e).__name__}: {e}",
                shadow=self._shadow)

        if not isinstance(body, dict):
            return FraudDecision(
                action="pass",
                reason="ml_unavailable — non-object response",
                shadow=self._shadow)

        score = body.get("score")
        if not isinstance(score, (int, float)):
            return FraudDecision(
                action="pass",
                reason="ml_unavailable — missing score field",
                shadow=self._shadow)

        model_version = str(body.get("model_version", "unknown"))
        action = _threshold_action(score)
        if self._shadow:
            # Shadow mode: record what WOULD have happened, but always pass
            return FraudDecision(
                action="pass",
                score=float(score),
                model_version=model_version,
                shadow=True,
                reason=f"shadow — would {action}")

        return FraudDecision(
            action=action,
            score=float(score),
            model_version=model_version,
            shadow=False,
            reason=f"score={score}")
