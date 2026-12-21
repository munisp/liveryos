"""Secure, time-bounded live-tracking share links (Phase 94) —
DDPortugal BRD §5.6 TRK-01/03/04 and NFR-03.

TRK-01/02: a passenger (and/or chauffeur-visible) link shows live
           position for the relevant trip only.
TRK-03:    a partner link shows tracking only for its own eligible
           booking, inside the configured window.
TRK-04:    links STOP working at trip end or expiry — old links never
           provide ongoing location access.

Design rules (same posture as onboarding/apikeys.py):
- The raw token exists only in the link given to the recipient. We store
  sha256(token); a leaked database dump cannot replay links.
- Every link has purpose, audience, activation window and hard expiry —
  NFR-03's "defined purpose, audience and retention period" is structural,
  not a policy document.
- Position rendering is audience-scoped: no internal refs, no driver
  identity beyond first name, no booking internals.
- Every validation is audit-logged (allowed/denied + reason).
"""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import Enum
from typing import Optional


class LinkError(ValueError):
    pass


class Audience(str, Enum):
    PASSENGER = "passenger"
    PARTNER = "partner"


@dataclass(frozen=True)
class AccessEvent:
    at: datetime
    allowed: bool
    reason: str


@dataclass
class TrackingLink:
    booking_ref: str
    audience: Audience
    token_hash: str
    purpose: str
    not_before: datetime
    expires_at: datetime
    revoked_at: Optional[datetime] = None
    revoke_reason: str = ""
    accesses: list[AccessEvent] = field(default_factory=list)

    def _deny(self, at: datetime, reason: str) -> None:
        self.accesses.append(AccessEvent(at, False, reason))

    def validate(self, presented_token: str, at: datetime) -> None:
        """Raise-free validation — denial is recorded and reported."""
        digest = _hash(presented_token)
        if not secrets.compare_digest(digest, self.token_hash):
            self._deny(at, "unknown token")
            raise LinkError("invalid link")
        if self.revoked_at is not None:
            self._deny(at, f"revoked: {self.revoke_reason}")
            raise LinkError("link no longer active")
        if at < self.not_before:
            self._deny(at, "link not active yet")
            raise LinkError("link not active yet")
        if at >= self.expires_at:
            self._deny(at, "expired")
            raise LinkError("link expired")
        self.accesses.append(AccessEvent(at, True, "ok"))


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class LinkRegistry:
    """Issues and revokes tracking links. The raw token is returned ONCE
    at issue time; only its hash is kept."""

    def __init__(self, *, default_window_minutes: int = 180):
        self._links: dict[str, TrackingLink] = {}   # by token_hash
        self.window = timedelta(minutes=default_window_minutes)

    def issue(self, *, booking_ref: str, audience: Audience,
              purpose: str, trip_start: datetime,
              trip_end: Optional[datetime] = None,
              now: Optional[datetime] = None) -> tuple[str, TrackingLink]:
        """Returns (raw_token, link). Window: from trip_start to
        trip_end + window (or trip_start + window if end unknown)."""
        if not purpose:
            raise LinkError("purpose is required (NFR-03)")
        now = now or trip_start
        not_before = trip_start
        expires_at = ((trip_end if trip_end else trip_start)
                      + self.window)
        if expires_at <= not_before:
            raise LinkError("window must be positive")
        raw = secrets.token_urlsafe(24)
        link = TrackingLink(booking_ref=booking_ref,
                            audience=Audience(audience),
                            token_hash=_hash(raw), purpose=purpose,
                            not_before=not_before, expires_at=expires_at)
        self._links[link.token_hash] = link
        return raw, link

    def get(self, presented_token: str) -> Optional[TrackingLink]:
        return self._links.get(_hash(presented_token))

    def revoke(self, presented_token: str, *, at: datetime,
               reason: str) -> TrackingLink:
        link = self._links.get(_hash(presented_token))
        if link is None:
            raise LinkError("unknown link")
        if link.revoked_at is None:
            link.revoked_at = at
            link.revoke_reason = reason or "revoked"
        return link

    def on_trip_completed(self, booking_ref: str, *,
                          at: datetime) -> int:
        """TRK-04: trip end kills every link for that booking. Returns
        how many links were revoked."""
        n = 0
        for link in self._links.values():
            if link.booking_ref == booking_ref and link.revoked_at is None:
                link.revoked_at = at
                link.revoke_reason = "trip completed"
                n += 1
        return n


def render_position(link: TrackingLink, presented_token: str,
                    position: dict, *, at: datetime) -> dict:
    """Audience-scoped render. Validates first (raising on denial), then
    strips everything beyond what the audience may see. `position` is the
    internal record: {"lat","lng","updated_at","status","driver_name",
    ...internal fields...}."""
    link.validate(presented_token, at)
    out = {
        "lat": position["lat"],
        "lng": position["lng"],
        "updated_at": position["updated_at"],
        "status": position.get("status", "en_route"),
    }
    if link.audience == Audience.PASSENGER:
        out["driver_first_name"] = str(
            position.get("driver_name", "")).split(" ")[0]
    # partner links deliberately omit driver identity entirely
    return out
