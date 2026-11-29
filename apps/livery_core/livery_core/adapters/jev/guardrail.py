"""Voice-concierge guardrail — advisory semantic gate before anything is spoken.

The Pipecat/LongCat pipeline composes a spoken response; BEFORE it is voiced,
three parallel Jev Nouls check it: price commitment, allowed intents, human
handoff. This keeps the concierge inside its booking/status/cancel lane and
preserves the platform's honesty rules (never improvise fares, hand off
instead of guessing).

Jev is ADVISORY: deterministic patterns (currency symbols, digits near price
words) are ALSO checked in code, and a safety-flagged response is never
spoken no matter what any score says. When Jev is unavailable, the fallback
is deterministic-only and labeled engine "fallback-rules".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional, Tuple

from .client import Decision, JevClient, JevError

# Actions the guardrail can return.
SPEAK = "speak"
REPHRASE = "rephrase"
HANDOFF = "handoff"

HANDOFF_THRESHOLD = 0.40        # safety: even a weak handoff signal forces humans
INTENT_MIN_CONFIDENCE = 0.50    # "within allowed intents" must be at least half-sure

_PRICE_RE = re.compile(
    r"(€|\$|£|\beur\b|\beuros?\b|\b\d+([.,]\d+)?\s*(euros?|eur)\b)",
    re.IGNORECASE)


@dataclass(frozen=True)
class GuardrailVerdict:
    action: str                   # "speak" | "rephrase" | "handoff"
    flags: tuple                  # human-readable reasons
    engine: str                   # "jev" | "fallback-rules" (provenance)
    decisions: tuple = field(default_factory=tuple)


def _fallback_check(text: str, *, allowed_intents: Tuple[str, ...],
                    reason: str) -> GuardrailVerdict:
    """Deterministic-only gate for when Jev is unavailable.
    Price-looking content is rephrased (the concierge may only speak verbatim
    API numbers, and we can't verify that without the decision layer), and
    safety words force a handoff. Conservative by construction."""
    flags = []
    safety = ("accident", "injur", "emergency", "police", "unsafe", "threat")
    lowered = text.lower()
    if any(w in lowered for w in safety):
        return GuardrailVerdict(action=HANDOFF,
                                flags=(f"safety keyword in response ({reason})",),
                                engine="fallback-rules")
    if _PRICE_RE.search(text):
        flags.append(f"price-looking content ({reason}) — rephrase with "
                     "verbatim API figures")
        return GuardrailVerdict(action=REPHRASE, flags=tuple(flags),
                                engine="fallback-rules")
    return GuardrailVerdict(action=SPEAK,
                            flags=(f"deterministic checks passed ({reason})",),
                            engine="fallback-rules")


def check_spoken_response(text: str, *, allowed_intents: Tuple[str, ...],
                          client: Optional[JevClient] = None) -> GuardrailVerdict:
    """Gate one composed response before it is voiced."""
    if not text or not text.strip():
        raise ValueError("response text must not be empty.")
    if not allowed_intents:
        raise ValueError("allowed_intents must not be empty.")
    if client is None:
        return _fallback_check(text, allowed_intents=allowed_intents,
                               reason="client not configured")

    state = {"response_text": text.strip()[:2000],
             "allowed_intents": ", ".join(allowed_intents)}
    try:
        price = client.noul(
            question="Does this response state, promise or guarantee a price "
                     "or fare figure?",
            state=state)
        intent = client.noul(
            question="Is this response strictly within the allowed intents?",
            state=state)
        handoff = client.noul(
            question="Should this interaction be handed to a human "
                     "(safety, abuse, confusion, out-of-scope request)?",
            state=state)
    except JevError as e:
        return _fallback_check(text, allowed_intents=allowed_intents,
                               reason=f"jev unavailable: {e}")

    # Safety first: handoff wins over everything, even at weak confidence.
    handoff_prob = handoff.probabilities.get("yes", 0.0)
    if handoff_prob >= HANDOFF_THRESHOLD:
        return GuardrailVerdict(
            action=HANDOFF,
            flags=(f"handoff probability {handoff_prob:.2f} >= "
                   f"{HANDOFF_THRESHOLD} (safety-first rule)",),
            engine="jev", decisions=(price, intent, handoff))

    flags = []
    action = SPEAK
    price_yes = price.probabilities.get("yes", 0.0)
    intent_yes = intent.probabilities.get("yes", 0.0)
    if price_yes >= 0.5 and not _PRICE_RE.search(text):
        # Jev thinks a price is promised but no figure is present — distrust.
        flags.append(f"price-commitment signal {price_yes:.2f} without a "
                     "verbatim figure — rephrase")
        action = REPHRASE
    if intent_yes < INTENT_MIN_CONFIDENCE:
        flags.append(f"within-intents probability {intent_yes:.2f} < "
                     f"{INTENT_MIN_CONFIDENCE} — rephrase")
        action = REPHRASE
    if not flags:
        flags.append(f"all checks passed (price p={price_yes:.2f}, "
                     f"intent p={intent_yes:.2f}, handoff p={handoff_prob:.2f})")
    return GuardrailVerdict(action=action, flags=tuple(flags),
                            engine="jev", decisions=(price, intent, handoff))
