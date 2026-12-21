"""Partner commercial policy checks (Phase 98) — DDPortugal BRD PRT-05.

Beyond rate cards and credit limits (already live), partners can carry:
- allowed_services: a restriction to specific service types;
- booking_cutoff_minutes: minimum lead time (bookings inside the
  cut-off are blocked or flagged);
- monthly account limit with current exposure.

Decision is explicit: blockers MUST stop the booking; flags are warnings
the dispatcher can override with a reason (which is then auditable).
Every decision carries its reasons — "system blocks or flags bookings
outside configured rules and records the reason" (BRD acceptance).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class PartnerPolicy:
    partner_ref: str
    account_active: bool = True
    allowed_services: frozenset[str] | None = None   # None = all
    booking_cutoff_minutes: int | None = None        # None = no cutoff
    credit_limit_minor: int = 0                      # 0 = unlimited

    def __post_init__(self):
        if self.booking_cutoff_minutes is not None \
                and self.booking_cutoff_minutes < 0:
            raise PolicyError("cut-off must be >= 0")
        if self.credit_limit_minor < 0:
            raise PolicyError("credit limit must be >= 0")


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    blockers: tuple[str, ...] = field(default_factory=tuple)
    flags: tuple[str, ...] = field(default_factory=tuple)


def check_booking(policy: PartnerPolicy, *, service: str,
                  pickup_at: datetime, now: datetime,
                  amount_minor: int,
                  outstanding_minor: int = 0) -> PolicyDecision:
    blockers, flags = [], []
    if not policy.account_active:
        blockers.append(f"partner {policy.partner_ref} account is inactive")
    if policy.allowed_services is not None and \
            service.strip().lower() not in \
            {s.lower() for s in policy.allowed_services}:
        blockers.append(
            f"service {service!r} is outside {policy.partner_ref}'s "
            "permitted services")
    if policy.booking_cutoff_minutes is not None:
        cutoff = pickup_at - timedelta(minutes=policy.booking_cutoff_minutes)
        if now > cutoff:
            blockers.append(
                f"inside booking cut-off ({policy.booking_cutoff_minutes} "
                "min before pickup)")
        elif now > cutoff - timedelta(minutes=60):
            flags.append("approaching booking cut-off")
    if policy.credit_limit_minor > 0:
        projected = outstanding_minor + amount_minor
        if projected > policy.credit_limit_minor:
            blockers.append(
                f"credit limit exceeded: outstanding {outstanding_minor} "
                f"+ this booking {amount_minor} > limit "
                f"{policy.credit_limit_minor} minor units")
        elif projected > int(policy.credit_limit_minor * 0.8):
            flags.append("credit exposure above 80% of limit")
    return PolicyDecision(allowed=not blockers,
                          blockers=tuple(sorted(blockers)),
                          flags=tuple(sorted(flags)))
