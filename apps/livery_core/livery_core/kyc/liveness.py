"""Liveness verification — challenge-response anti-spoofing.

The protocol: the platform issues a one-time, short-lived challenge (a
randomized action sequence the subject must perform on camera); the
liveness engine (open-source anti-spoof stack, e.g. MiniFASNet-class face
anti-spoofing plus challenge matching) scores the response.

Honesty rules:
- Challenges are one-time and short-lived (90s). Replay or expiry is
  REJECTED — a reused challenge proves nothing about a live human.
- Score below threshold -> fail (reject); near threshold -> review.
  We never auto-pass.
- Engine provenance is labeled ("liveness" or "manual_review"). No engine
  configured -> the case routes to manual review, never faked.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

Transport = Callable[[str, str, dict, dict, float], "tuple[int, dict]"]

CHALLENGE_TTL = timedelta(seconds=90)
ACTIONS = ("blink_twice", "turn_left", "turn_right", "nod", "smile")


class LivenessError(RuntimeError):
    pass


@dataclass(frozen=True)
class LivenessChallenge:
    challenge_id: str
    case_id: str
    actions: tuple
    issued_at: datetime
    expires_at: datetime
    used: bool = False

    def usable(self, now: datetime) -> bool:
        return not self.used and now < self.expires_at


@dataclass(frozen=True)
class LivenessResult:
    verdict: str                       # "pass" | "fail" | "review"
    score: Optional[float]
    engine: str                        # provenance
    detail: str = ""


class LivenessVerifier:
    """Issues challenges and scores responses via an injectable engine."""

    def __init__(self, *, transport: Optional[Transport] = None,
                 endpoint: str = "http://liveness:8090",
                 threshold: float = 0.85, review_band: float = 0.10,
                 timeout_s: float = 30.0):
        self._transport = transport
        self._endpoint = endpoint.rstrip("/")
        self._threshold = threshold
        self._review_band = review_band
        self._timeout = timeout_s
        self._challenges: "dict[str, LivenessChallenge]" = {}

    def issue_challenge(self, *, case_id: str, n_actions: int = 2,
                        now: Optional[datetime] = None) -> LivenessChallenge:
        if not case_id:
            raise LivenessError("case_id required")
        if not 1 <= n_actions <= len(ACTIONS):
            raise LivenessError(f"n_actions must be 1..{len(ACTIONS)}")
        now = now or datetime.now(timezone.utc)
        actions = tuple(secrets.SystemRandom().sample(list(ACTIONS), n_actions))
        ch = LivenessChallenge(
            challenge_id=secrets.token_hex(12), case_id=case_id,
            actions=actions, issued_at=now, expires_at=now + CHALLENGE_TTL)
        self._challenges[ch.challenge_id] = ch
        return ch

    def verify(self, *, challenge_id: str, response_b64: str,
               now: Optional[datetime] = None) -> LivenessResult:
        """Score a challenge response. The challenge is CONSUMED regardless
        of outcome — a second attempt needs a fresh challenge."""
        now = now or datetime.now(timezone.utc)
        ch = self._challenges.get(challenge_id)
        if ch is None:
            raise LivenessError("unknown challenge — never issued here")
        if ch.used:
            raise LivenessError("challenge already used — replay rejected")
        ch = LivenessChallenge(ch.challenge_id, ch.case_id, ch.actions,
                               ch.issued_at, ch.expires_at, used=True)
        self._challenges[ch.challenge_id] = ch   # consume first, always
        if now >= ch.expires_at:
            return LivenessResult("fail", None, "liveness",
                                  "challenge expired")

        if self._transport is None:
            return LivenessResult("review", None, "manual_review",
                                  "no liveness engine configured — human "
                                  "verification required")
        status, body = self._transport(
            "POST", f"{self._endpoint}/verify",
            {"actions": list(ch.actions), "response_b64": response_b64},
            {}, self._timeout)
        if status != 200:
            raise LivenessError(f"liveness service status {status}")
        score = float(body.get("score", 0.0))
        if not (0.0 <= score <= 1.0):
            raise LivenessError(f"liveness score out of range: {score}")
        if score >= self._threshold:
            verdict = "pass"
        elif score >= self._threshold - self._review_band:
            verdict = "review"
        else:
            verdict = "fail"
        return LivenessResult(verdict, round(score, 4), "liveness",
                              str(body.get("detail", "")))
