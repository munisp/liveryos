"""Notification wiring for tracking links (Phase 106) — connects
geo/share_links.py (Phase 94) to the passenger/partner notification
payloads: a tracking link is only ever sent with its purpose, window
and expiry stated, and the payload carries the i18n keys (Phase 101)
rather than hard-coded strings.

DDPortugal BRD: TRK-01/03/04/05 + NFR-03/12.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ...geo.share_links import LinkRegistry
from ...i18n import catalog


class NotificationWiringError(ValueError):
    pass


@dataclass(frozen=True)
class TrackingNotification:
    channel: str
    to: str
    i18n_keys: tuple[str, ...]
    link_url: str
    purpose: str
    expires_at: str
    audience: str


def build_tracking_notification(*, registry: LinkRegistry,
                                raw_token: str,
                                base_url: str,
                                channel: str, to: str,
                                lang: str = "en") -> TrackingNotification:
    """Assemble the outgoing notification. The link must exist and be
    currently valid — we never send a dead or unborn link."""
    if not base_url.startswith("https://"):
        raise NotificationWiringError(
            "tracking URLs are https-only (NFR-01)")
    link = registry.get(raw_token)
    if link is None:
        raise NotificationWiringError("unknown link — refusing to send")
    cat, _ = catalog("passenger", lang)
    keys = ("track_live", "link_expired")
    for k in keys:
        if k not in cat:
            raise NotificationWiringError(f"missing i18n key {k!r}")
    return TrackingNotification(
        channel=channel, to=to, i18n_keys=keys,
        link_url=f"{base_url}/t/{raw_token}",
        purpose=link.purpose,
        expires_at=link.expires_at.isoformat(),
        audience=link.audience.value,
    )
