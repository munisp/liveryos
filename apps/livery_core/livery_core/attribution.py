"""Demand attribution (Phase 100) — DDPortugal BRD §6 commercial control.

"The platform must distinguish platform-generated demand from existing
DDPortugal business. A booking should not attract a demand-generation
commission solely because it is processed through LiveryOS."

Attribution is explicit, auditable and NEVER guessed:
1. An explicit operator/partner marker wins (someone attested it).
2. A platform campaign/marketing source → PLATFORM_GENERATED.
3. A partner-referred booking → PARTNER_REFERRED.
4. A customer whose first contact predates the platform go-live →
   EXISTING_BUSINESS.
5. Anything else → UNKNOWN, and UNKNOWN attracts NO commission.
   Attestation (with actor + reason) is the only way to change an
   UNKNOWN or override a derived origin.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Optional


class AttributionError(ValueError):
    pass


class DemandOrigin(str, Enum):
    PLATFORM_GENERATED = "platform_generated"
    PARTNER_REFERRED = "partner_referred"
    EXISTING_BUSINESS = "existing_business"
    UNKNOWN = "unknown"


PLATFORM_SOURCES = frozenset({
    "website", "instagram", "google_ads", "marketing_engine", "whatsapp",
})


@dataclass(frozen=True)
class Attribution:
    booking_ref: str
    origin: DemandOrigin
    evidence: str
    attested_by: str = ""          # empty = derived, not attested
    attestation_reason: str = ""


def attribute_booking(*, booking_ref: str,
                      channel: str,
                      platform_go_live: datetime,
                      customer_first_seen: Optional[datetime] = None,
                      partner_ref: str = "",
                      explicit_origin: str = "",
                      explicit_actor: str = "",
                      explicit_reason: str = "") -> Attribution:
    if explicit_origin:
        if not explicit_actor or not explicit_reason:
            raise AttributionError(
                "explicit origin requires actor and reason — an "
                "unattributed override is not audit")
        try:
            origin = DemandOrigin(explicit_origin)
        except ValueError:
            raise AttributionError(
                f"unknown explicit origin {explicit_origin!r}")
        return Attribution(booking_ref, origin,
                           f"explicitly attested by {explicit_actor}",
                           explicit_actor, explicit_reason)
    ch = (channel or "").strip().lower()
    if ch in PLATFORM_SOURCES:
        return Attribution(booking_ref, DemandOrigin.PLATFORM_GENERATED,
                           f"channel {ch!r} is a platform acquisition "
                           "channel")
    if partner_ref:
        return Attribution(booking_ref, DemandOrigin.PARTNER_REFERRED,
                           f"booked via partner {partner_ref!r}")
    if customer_first_seen and customer_first_seen < platform_go_live:
        return Attribution(booking_ref, DemandOrigin.EXISTING_BUSINESS,
                           "customer first seen "
                           f"{customer_first_seen:%Y-%m-%d}, before "
                           f"platform go-live {platform_go_live:%Y-%m-%d}")
    return Attribution(booking_ref, DemandOrigin.UNKNOWN,
                       "no platform-acquisition evidence and no "
                       "pre-platform customer history — commission "
                       "cannot be inferred")


def commission_eligible(a: Attribution) -> tuple[bool, str]:
    """§6 control: only demand the platform demonstrably GENERATED or
    PARTNER-referred can carry a demand-generation commission."""
    if a.origin in (DemandOrigin.PLATFORM_GENERATED,
                    DemandOrigin.PARTNER_REFERRED):
        return True, (f"{a.origin.value}: commissionable demand "
                      f"({a.evidence})")
    if a.origin == DemandOrigin.EXISTING_BUSINESS:
        return False, ("existing DDPortugal business — processing "
                       "through the platform is not demand generation")
    return False, ("unknown origin — no commission without attestation "
                   "(BRD §6 commercial control)")
