"""Jev decision-layer client (TypeSafe AI — typesafe.ai).

Jev is a CLASSIFIER, not a chat model: input + output schema go in, a
probability distribution over predefined choices comes out (~200 ms). LiveryOS
uses it for fast, repeatable routing decisions — never for money math, dates
or predictions (Jev's documented weaknesses; deterministic logic stays in
code).

Honesty rules (same platform discipline):
- A client without credentials/transport REFUSES to answer (NotConfiguredError)
  — callers fall back to labeled rule-based logic; decisions are never faked.
- Every Decision carries provenance: engine "jev". Fallback paths elsewhere
  carry engine "fallback-rules". No silent swaps.
- Jev output is ADVISORY. Thresholds are validated per tenant; safety-critical
  flags force human escalation regardless of score.
- PII fencing: forbidden keys (name/email/phone/address) are rejected BEFORE
  any wire call (PIIFenceError). We send pseudonymized booking metadata only
  — GDPR: minimize what leaves the platform.

Transport injection mirrors the payments adapters:
transport(method, path, payload, headers, timeout) -> (status_code, dict).
Production wires HTTPS; tests wire fakes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

Transport = Callable[[str, str, dict, dict, float], "tuple[int, dict]"]

MAX_CHOICES = 255          # Jev documented cap for Choice questions
MIN_SCORE_LEVELS = 2
MAX_SCORE_LEVELS = 10      # Jev Score questions: 2-10 ordered levels


class JevError(RuntimeError):
    """Provider returned an error or an unparseable response."""


class JevTimeout(JevError):
    """No answer in time — caller may retry the SAME question idempotently."""


class NotConfiguredError(JevError):
    """Missing credentials/transport. Refusing beats pretending."""


class PIIFenceError(JevError):
    """State contains personal-data keys. Pseudonymize BEFORE deciding."""


# Keys that must never leave the platform in a Jev state payload.
FORBIDDEN_STATE_KEYS = frozenset({
    "name", "first_name", "last_name", "full_name",
    "email", "email_address", "phone", "phone_number", "mobile",
    "address", "street", "postcode", "zip",
    "passport", "id_number", "ssn", "vat_number",
    "card_number", "iban",
})


def check_state(state: dict) -> dict:
    """Reject state containing personal-data keys. Returns the state unchanged."""
    bad = {k for k in state if k.lower() in FORBIDDEN_STATE_KEYS}
    if bad:
        raise PIIFenceError(
            f"state contains forbidden personal-data keys: {sorted(bad)}. "
            "Send pseudonymized metadata (ids, counts, enums) — never PII."
        )
    if not state:
        raise JevError("state must not be empty — Jev decides on what you give it.")
    return state


@dataclass(frozen=True)
class Decision:
    """Normalized Jev answer.

    probabilities: label -> probability (normalized to sum ~1.0).
    value: the top answer (option label | score int | True/False for noul).
    confidence: top probability. engine: provenance, always "jev" here.
    """
    question: str
    question_type: str                  # "choice" | "score" | "noul"
    value: object
    probabilities: dict
    confidence: float
    engine: str = "jev"


def _normalize(probs: dict, ctx: str) -> dict:
    if not probs:
        raise JevError(f"{ctx}: provider returned no probabilities.")
    out = {}
    for k, v in probs.items():
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise JevError(f"{ctx}: probability for {k!r} is not numeric: {v!r}.")
        if f < 0.0 or f > 1.0:
            raise JevError(f"{ctx}: probability for {k!r} out of range: {f}.")
        out[str(k)] = f
    total = sum(out.values())
    if total <= 0.0:
        raise JevError(f"{ctx}: probabilities sum to zero.")
    if abs(total - 1.0) > 0.05:
        out = {k: v / total for k, v in out.items()}   # tolerant renormalize
    return out


def _top(probs: dict):
    label = max(probs, key=probs.get)
    return label, probs[label]


class JevClient:
    """Thin, honest client for the Jev decision endpoint."""

    def __init__(self, *, api_key: Optional[str] = None,
                 base_url: str = "https://api.typesafe.ai",
                 transport: Optional[Transport] = None,
                 timeout_s: float = 5.0):
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._transport = transport
        self._timeout = timeout_s

    def _require(self):
        if not self._api_key or self._transport is None:
            raise NotConfiguredError(
                "JevClient needs api_key + transport. Without them we refuse "
                "to answer — callers must use the labeled rule-based fallback."
            )

    def _ask(self, payload: dict, ctx: str) -> dict:
        self._require()
        headers = {"authorization": f"Bearer {self._api_key}",
                   "content-type": "application/json"}
        try:
            status, body = self._transport("POST", f"{self._base_url}/v1/decide",
                                           payload, headers, self._timeout)
        except TimeoutError as e:
            raise JevTimeout(f"{ctx}: provider timeout — safe to retry.") from e
        if status == 429 or status >= 500:
            raise JevError(f"{ctx}: provider status {status} — retryable.")
        if status != 200:
            raise JevError(f"{ctx}: provider status {status}: {body!r}.")
        if not isinstance(body, dict) or "probabilities" not in body:
            raise JevError(f"{ctx}: unparseable provider response: {body!r}.")
        return body

    def choice(self, *, question: str, state: dict, options: tuple) -> Decision:
        """Pick among `options` (2..255) with a probability per option."""
        opts = tuple(str(o) for o in options)
        if len(opts) < 2:
            raise JevError(f"choice needs >= 2 options, got {len(opts)}.")
        if len(opts) > MAX_CHOICES:
            raise JevError(f"choice supports at most {MAX_CHOICES} options (Jev cap).")
        if len(set(opts)) != len(opts):
            raise JevError("choice options must be unique.")
        check_state(state)
        body = self._ask({"type": "choice", "question": question,
                          "state": state, "options": list(opts)},
                         "choice")
        probs = _normalize(body["probabilities"], "choice")
        missing = set(opts) - set(probs)
        if missing:
            raise JevError(f"choice: provider omitted options {sorted(missing)}.")
        label, conf = _top(probs)
        return Decision(question=question, question_type="choice",
                        value=label, probabilities=probs, confidence=conf)

    def score(self, *, question: str, state: dict, levels: int) -> Decision:
        """Ordered scale 2..10 (e.g. lead quality 1-5). Value is the modal level."""
        if levels < MIN_SCORE_LEVELS or levels > MAX_SCORE_LEVELS:
            raise JevError(f"score levels must be 2..{MAX_SCORE_LEVELS}, got {levels}.")
        check_state(state)
        body = self._ask({"type": "score", "question": question,
                          "state": state, "levels": levels},
                         "score")
        probs = _normalize(body["probabilities"], "score")
        label, conf = _top(probs)
        try:
            value = int(label)
        except ValueError:
            raise JevError(f"score: provider returned non-integer level {label!r}.")
        if value < 1 or value > levels:
            raise JevError(f"score: level {value} outside 1..{levels}.")
        return Decision(question=question, question_type="score",
                        value=value, probabilities=probs, confidence=conf)

    def noul(self, *, question: str, state: dict) -> Decision:
        """Yes/no probability. Value True means 'yes' is the modal answer."""
        check_state(state)
        body = self._ask({"type": "noul", "question": question,
                          "state": state},
                         "noul")
        probs = _normalize(body["probabilities"], "noul")
        if set(probs) - {"yes", "no"}:
            raise JevError(f"noul: unexpected labels {sorted(probs)}.")
        label, conf = _top(probs)
        return Decision(question=question, question_type="noul",
                        value=(label == "yes"), probabilities=probs,
                        confidence=conf)
