"""Agency growth & incentive programme (Phase 102) — DDPortugal BRD §5.10.

INC-01: annual partner revenue targets with defined period and baseline.
INC-02: progress against agreed growth tiers, calculated by documented
        rules.
INC-03: service credits (non-cash incentives) with amount, eligibility,
        expiry and redemption — visible and auditable.
INC-04: partner growth report for commercial reviews.

Rules:
- Eligible turnover is computed from CONFIRMED billed bookings only —
  the eligible-revenue definition is part of the signed-off policy
  (BRD §6), and it is on the policy object, not in tribal knowledge.
- Growth is measured against the partner's BASELINE (previous period
  turnover). A tier is reached only when eligible turnover exceeds
  baseline * (1 + tier growth threshold).
- Credits expire. Redeeming an expired credit fails loudly; redeemed
  amounts are never resurrected.
- Money: integer minor units, one currency per partner program.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from enum import Enum


class IncentiveError(ValueError):
    pass


@dataclass(frozen=True)
class GrowthTier:
    name: str
    growth_bp: int                 # growth over baseline, basis points
    credit_minor: int              # service credit earned at this tier

    def __post_init__(self):
        if not 0 < self.growth_bp <= 100000:
            raise IncentiveError("tier growth must be 0..100000 bp")
        if self.credit_minor < 0:
            raise IncentiveError("credit must be >= 0")


@dataclass(frozen=True)
class IncentiveProgram:
    """INC-01: one partner's annual program."""
    partner_ref: str
    period_start: date
    period_end: date
    baseline_minor: int            # previous-period eligible turnover
    target_minor: int              # DDPortugal-agreed annual target
    currency: str
    tiers: tuple[GrowthTier, ...]

    def __post_init__(self):
        if self.period_end <= self.period_start:
            raise IncentiveError("period must be positive")
        if self.baseline_minor < 0 or self.target_minor < 0:
            raise IncentiveError("baseline/target must be >= 0")
        if not self.tiers:
            raise IncentiveError("program needs at least one tier")
        bps = [t.growth_bp for t in self.tiers]
        if bps != sorted(bps):
            raise IncentiveError("tiers must be ascending by growth")
        object.__setattr__(self, "currency", self.currency.upper())


class CreditStatus(str, Enum):
    ACTIVE = "active"
    REDEEMED = "redeemed"
    EXPIRED = "expired"


@dataclass(frozen=True)
class ServiceCredit:
    credit_id: str
    partner_ref: str
    amount_minor: int
    currency: str
    tier: str
    issued_on: date
    expires_on: date
    status: CreditStatus = CreditStatus.ACTIVE
    redeemed_on: date | None = None

    def __post_init__(self):
        if self.expires_on <= self.issued_on:
            raise IncentiveError("credit must expire after issuance")
        if self.amount_minor <= 0:
            raise IncentiveError("credit amount must be positive")


def evaluate(program: IncentiveProgram,
             eligible_turnover_minor: int, *,
             on: date) -> dict:
    """INC-02: progress against tiers. Rules are stated in the result so
    the number is explainable in a commercial review."""
    if eligible_turnover_minor < 0:
        raise IncentiveError("turnover must be >= 0")
    in_period = program.period_start <= on <= program.period_end
    reached: list[GrowthTier] = []
    if program.baseline_minor == 0:
        # no baseline → growth measured against zero is undefined;
        # documented rule: tiers evaluate against TARGET instead
        for t in program.tiers:
            if eligible_turnover_minor >= program.target_minor * \
                    Decimal(t.growth_bp) / 10000:
                reached.append(t)
        rule = "no baseline — tiers measured against the annual target"
    else:
        growth = Decimal(eligible_turnover_minor
                         - program.baseline_minor) \
            / Decimal(program.baseline_minor)
        for t in program.tiers:
            if growth >= Decimal(t.growth_bp) / 10000:
                reached.append(t)
        rule = "growth over baseline: (turnover - baseline) / baseline"
    return {
        "partner_ref": program.partner_ref,
        "period": f"{program.period_start}..{program.period_end}",
        "in_period": in_period,
        "baseline_minor": program.baseline_minor,
        "target_minor": program.target_minor,
        "eligible_turnover_minor": eligible_turnover_minor,
        "progress_to_target_pct": (
            float(Decimal(eligible_turnover_minor)
                  / Decimal(program.target_minor) * 100)
            if program.target_minor else None),
        "tiers_reached": [t.name for t in reached],
        "credit_earned_minor": sum(t.credit_minor for t in reached),
        "rule": rule,
    }


class CreditWallet:
    """INC-03: credit lifecycle with expiry enforcement."""

    def __init__(self) -> None:
        self._credits: dict[str, ServiceCredit] = {}

    def issue(self, credit: ServiceCredit) -> ServiceCredit:
        if credit.credit_id in self._credits:
            raise IncentiveError(f"duplicate credit {credit.credit_id!r}")
        self._credits[credit.credit_id] = credit
        return credit

    def _current(self, credit_id: str, on: date) -> ServiceCredit:
        c = self._credits.get(credit_id)
        if c is None:
            raise IncentiveError(f"unknown credit {credit_id!r}")
        if c.status == CreditStatus.ACTIVE and on > c.expires_on:
            c = replace(c, status=CreditStatus.EXPIRED)
            self._credits[credit_id] = c
        return c

    def redeem(self, credit_id: str, *, on: date) -> ServiceCredit:
        c = self._current(credit_id, on)
        if c.status == CreditStatus.EXPIRED:
            raise IncentiveError(
                f"credit {credit_id!r} expired on {c.expires_on}")
        if c.status == CreditStatus.REDEEMED:
            raise IncentiveError(f"credit {credit_id!r} already redeemed")
        c = replace(c, status=CreditStatus.REDEEMED, redeemed_on=on)
        self._credits[credit_id] = c
        return c

    def statement(self, partner_ref: str, *, on: date) -> dict:
        credits = [self._current(cid, on) for cid, c in
                   self._credits.items() if c.partner_ref == partner_ref]
        by_status = {}
        for c in credits:
            by_status[c.status.value] = \
                by_status.get(c.status.value, 0) + c.amount_minor
        return {"partner_ref": partner_ref, "as_of": str(on),
                "totals_minor": by_status,
                "credits": sorted(credits, key=lambda c: c.credit_id)}


def growth_report(program: IncentiveProgram,
                  eligible_turnover_minor: int, *,
                  on: date,
                  wallet: CreditWallet | None = None) -> dict:
    """INC-04: the commercial-review document."""
    ev = evaluate(program, eligible_turnover_minor, on=on)
    report = {
        **ev,
        "growth_vs_baseline_pct": (
            float((Decimal(eligible_turnover_minor)
                   - Decimal(program.baseline_minor))
                  / Decimal(program.baseline_minor) * 100)
            if program.baseline_minor else None),
    }
    if wallet is not None:
        report["credits"] = wallet.statement(program.partner_ref, on=on)
    return report
