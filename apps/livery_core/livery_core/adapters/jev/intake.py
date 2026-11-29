"""Concierge intake wiring — triage + guardrail on the canonical event path.

The concierge-engine side (demand) hands inbound WhatsApp/voice requests to
LiveryOS. Every inbound message is triaged (intent + complexity -> route) and
the decision is emitted as a canonical event so the outbox, BI and audit
trail all see the SAME shape — with provenance ("jev" | "fallback-rules")
carried in the payload. Outgoing voice responses are gated before being
spoken; a gated (rephrased/handoff) response is ALSO emitted — silent
rewrites are how trust dies.

Pure producers: this module returns Events; enqueueing belongs to the
outbox layer (same as booking/trip producers).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional, Tuple

from ..events import Event
from .client import JevClient
from .guardrail import GuardrailVerdict, check_spoken_response
from .triage import RoutingThresholds, TriageResult, triage_request


def _now() -> datetime:
    return datetime.now(timezone.utc)


def request_triaged(tenant: str, *, channel: str, result: TriageResult,
                    occurred_at: Optional[datetime] = None) -> Event:
    """Canonical event for one triaged inbound concierge request.
    Engine provenance is IN the payload — BI can split jev vs fallback
    decision quality instead of pretending they are the same."""
    confidence = None
    if result.decisions:
        confidence = round(result.decisions[0].confidence, 4)
    return Event("concierge.request_triaged", tenant, occurred_at or _now(), {
        "channel": channel,
        "intent": result.intent,
        "complexity": result.complexity,
        "action": result.action,
        "confidence": confidence,          # None on fallback — honest absence
        "engine": result.engine,           # "jev" | "fallback-rules"
        "reason": result.reason,
    })


def voice_response_gated(tenant: str, *, verdict: GuardrailVerdict,
                         occurred_at: Optional[datetime] = None) -> Event:
    """Canonical event for a gated outgoing voice response."""
    return Event("voice.response_gated", tenant, occurred_at or _now(), {
        "action": verdict.action,          # "speak" | "rephrase" | "handoff"
        "engine": verdict.engine,
        "flags": list(verdict.flags),
    })


class ConciergeIntake:
    """One inbound pipeline: triage messages, gate voice responses."""

    def __init__(self, *, tenant: str, client: Optional[JevClient] = None,
                 thresholds: Optional[RoutingThresholds] = None,
                 allowed_intents: Tuple[str, ...] = (
                     "create_booking", "status_lookup", "cancel_request")):
        if not tenant:
            raise ValueError("tenant required — intake events are tenant-scoped")
        self._tenant = tenant
        self._client = client
        self._thresholds = thresholds
        self._allowed_intents = tuple(allowed_intents)

    def handle_message(self, text: str, *, channel: str,
                       occurred_at: Optional[datetime] = None,
                       extra_state: Optional[dict] = None
                       ) -> "tuple[TriageResult, Event]":
        """Triage one inbound message and produce its canonical event."""
        if channel not in ("whatsapp", "voice", "portal", "widget"):
            raise ValueError(f"unknown channel {channel!r}")
        result = triage_request(text, client=self._client,
                                thresholds=self._thresholds,
                                extra_state=extra_state)
        event = request_triaged(self._tenant, channel=channel, result=result,
                                occurred_at=occurred_at)
        return result, event

    def handle_outgoing_response(self, text: str,
                                 occurred_at: Optional[datetime] = None
                                 ) -> "tuple[GuardrailVerdict, Optional[Event]]":
        """Gate one composed voice response. An event is emitted only when
        the response is NOT spoken verbatim — clean responses don't need an
        audit row, gated ones do."""
        verdict = check_spoken_response(text, allowed_intents=self._allowed_intents,
                                        client=self._client)
        event = None
        if verdict.action != "speak":
            event = voice_response_gated(self._tenant, verdict=verdict,
                                         occurred_at=occurred_at)
        return verdict, event
