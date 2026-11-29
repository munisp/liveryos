"""Concierge Engine request triage — the video's "front of the queue" pattern.

Every inbound concierge request (WhatsApp, voice, portal) is classified by
intent and complexity. High-confidence, simple requests go to the instant
auto-quote path; low confidence or high complexity routes to a human
concierge; the middle band gets LLM assistance. Cheap per-record decisions
make the queue cheap — Jev's own advisory limits apply.

Provenance discipline: when Jev is not configured or errors, routing falls
back to conservative keyword rules labeled engine "fallback-rules". A
fallback NEVER auto-quotes — uncertain demand goes to humans.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .client import Decision, JevClient, JevError

INTENTS = ("transport", "dining", "hotel", "multi_service", "unclear")
COMPLEXITY_LEVELS = 5

ACTIONS = ("auto_quote", "llm_assist", "human")


@dataclass(frozen=True)
class RoutingThresholds:
    """Tenant-tunable. Auto-quote demands BOTH high confidence and low
    complexity — automation never outruns certainty."""
    auto_quote_min_confidence: float = 0.80
    auto_quote_max_complexity: int = 2
    llm_assist_min_confidence: float = 0.50


@dataclass(frozen=True)
class TriageResult:
    intent: str
    complexity: int
    action: str                     # "auto_quote" | "llm_assist" | "human"
    reason: str
    engine: str                     # "jev" | "fallback-rules" (provenance)
    decisions: tuple = field(default_factory=tuple)  # raw Decision(s) when jev


def _route(intent: str, confidence: float, complexity: int,
           thresholds: RoutingThresholds) -> str:
    if intent == "unclear":
        return "human"
    if (confidence >= thresholds.auto_quote_min_confidence
            and complexity <= thresholds.auto_quote_max_complexity):
        return "auto_quote"
    if confidence >= thresholds.llm_assist_min_confidence:
        return "llm_assist"
    return "human"


_TRANSPORT_KEYWORDS = ("ride", "car", "airport", "pickup", "transfer",
                       "chauffeur", "driver", "drop off", "drop-off")
_DINING_KEYWORDS = ("restaurant", "table", "dinner", "lunch", "reservation")
_HOTEL_KEYWORDS = ("hotel", "room", "check-in", "check in", "suite", "stay")


def fallback_triage(text: str, *, reason: str) -> TriageResult:
    """Keyword rules for when Jev is unavailable. Conservative: keyword hits
    still need a human to confirm (llm_assist), everything else goes human.
    A fallback NEVER auto-quotes — provenance is labeled so logs know why."""
    t = text.lower()
    hits = 0
    intent = "unclear"
    for kw, cand in ((_TRANSPORT_KEYWORDS, "transport"),
                     (_DINING_KEYWORDS, "dining"),
                     (_HOTEL_KEYWORDS, "hotel")):
        if any(k in t for k in kw):
            hits += 1
            intent = cand
    if hits > 1:
        intent = "multi_service"
    if intent == "unclear":
        action = "human"
    else:
        action = "llm_assist"     # keyword confidence is never auto-quote grade
    return TriageResult(
        intent=intent, complexity=COMPLEXITY_LEVELS, action=action,
        reason=f"fallback-rules ({reason}); keyword intent={intent}, "
               "routed conservatively — no auto-quote without Jev confidence",
        engine="fallback-rules", decisions=())


def triage_request(text: str, *, client: Optional[JevClient] = None,
                   thresholds: Optional[RoutingThresholds] = None,
                   extra_state: Optional[dict] = None) -> TriageResult:
    """Classify one inbound concierge request and decide its route."""
    if not text or not text.strip():
        raise ValueError("request text must not be empty.")
    thresholds = thresholds or RoutingThresholds()
    if client is None:
        return fallback_triage(text, reason="client not configured")

    state = {"text": text.strip()[:2000]}
    if extra_state:
        state.update(extra_state)
    try:
        intent_d = client.choice(
            question="What kind of service is this request asking for?",
            state=state, options=INTENTS)
        complexity_d = client.score(
            question="How complex is fulfilling this request "
                     "(1 = single simple booking, 5 = multi-leg/VIP/custom)?",
            state=state, levels=COMPLEXITY_LEVELS)
    except JevError as e:
        return fallback_triage(text, reason=f"jev unavailable: {e}")

    action = _route(str(intent_d.value), intent_d.confidence,
                    int(complexity_d.value), thresholds)
    return TriageResult(
        intent=str(intent_d.value), complexity=int(complexity_d.value),
        action=action,
        reason=(f"jev: intent={intent_d.value} (p={intent_d.confidence:.2f}), "
                f"complexity={complexity_d.value}/5 → {action}"),
        engine="jev", decisions=(intent_d, complexity_d))
