"""Periodic affiliate settlement statements.

GA gives affiliates a periodic statement of farm-in/farm-out money. This
module aggregates per-booking FarmSettlement records into a per-partner,
per-currency statement. Hard rules:

- currencies are NEVER blended or converted — each currency gets its own
  bucket and its own totals; a statement covering EUR+NGN shows both,
  separately, forever.
- per-booking-quote settlements (money fields None) are NOT silently
  treated as zero: they land in `unpriced_lines` and are excluded from
  totals, loudly counted.
- statement_id is deterministic (sha256 over content) so regeneration is
  idempotent and duplicates are detectable.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Optional

from .engine import FarmSettlement

STATEMENT_VERSION = "stmt/1.0"


class StatementError(RuntimeError):
    pass


@dataclass(frozen=True)
class CurrencyBucket:
    currency: str
    farm_out_count: int = 0
    farm_out_gross_minor: int = 0
    farm_out_partner_minor: int = 0     # what we owe the partner
    farm_out_operator_minor: int = 0
    farm_in_count: int = 0
    farm_in_gross_minor: int = 0
    farm_in_our_minor: int = 0          # what the partner owes us
    farm_in_originator_minor: int = 0

    @property
    def net_minor(self) -> int:
        """Net from OUR perspective: + means partner owes us."""
        return self.farm_in_our_minor - self.farm_out_partner_minor


@dataclass(frozen=True)
class PartnerStatement:
    statement_id: str
    tenant: str
    partner_ref: str
    period_start: datetime
    period_end: datetime
    buckets: tuple                      # tuple[CurrencyBucket], sorted by ccy
    unpriced_lines: tuple               # tuple[str] booking_refs, honestly counted
    line_count: int
    version: str = STATEMENT_VERSION

    def bucket(self, currency: str) -> Optional[CurrencyBucket]:
        for b in self.buckets:
            if b.currency == currency:
                return b
        return None


def _statement_id(tenant: str, partner_ref: str, start: datetime,
                  end: datetime, settlements: list[FarmSettlement]) -> str:
    canon = json.dumps({
        "tenant": tenant, "partner": partner_ref,
        "start": start.isoformat(), "end": end.isoformat(),
        "lines": sorted(
            f"{s.booking_ref}|{s.direction}|{s.gross_minor}|"
            f"{s.partner_minor}|{s.operator_minor}|{s.currency}"
            for s in settlements),
    }, sort_keys=True)
    return "stmt_" + hashlib.sha256(canon.encode()).hexdigest()[:24]


def build_statement(tenant: str, partner_ref: str,
                    period_start: datetime, period_end: datetime,
                    settlements: Iterable[FarmSettlement]) -> PartnerStatement:
    """Aggregate settlements for ONE partner in ONE period. Settlements for
    other partners or outside the window are refused, not silently included."""
    if period_end <= period_start:
        raise StatementError("period_end must be after period_start")
    lines = sorted(settlements, key=lambda s: (s.booking_ref, s.direction))
    unpriced: list[str] = []
    acc: dict[str, dict] = {}
    for s in lines:
        if s.tenant != tenant or s.partner_ref != partner_ref:
            raise StatementError(
                f"settlement {s.booking_ref} belongs to "
                f"{s.tenant}/{s.partner_ref}, not {tenant}/{partner_ref}")
        if not (period_start <= s.settled_at <= period_end):
            raise StatementError(
                f"settlement {s.booking_ref} settled at {s.settled_at} "
                f"outside period {period_start}..{period_end}")
        if s.partner_minor is None or s.operator_minor is None:
            unpriced.append(s.booking_ref)
            continue
        b = acc.setdefault(s.currency, dict(
            farm_out_count=0, farm_out_gross_minor=0, farm_out_partner_minor=0,
            farm_out_operator_minor=0, farm_in_count=0, farm_in_gross_minor=0,
            farm_in_our_minor=0, farm_in_originator_minor=0))
        if s.direction == "farm_out":
            b["farm_out_count"] += 1
            b["farm_out_gross_minor"] += s.gross_minor
            b["farm_out_partner_minor"] += s.partner_minor
            b["farm_out_operator_minor"] += s.operator_minor
        elif s.direction == "farm_in":
            b["farm_in_count"] += 1
            b["farm_in_gross_minor"] += s.gross_minor
            b["farm_in_our_minor"] += s.partner_minor       # our share
            b["farm_in_originator_minor"] += s.operator_minor
        else:
            raise StatementError(f"unknown direction {s.direction!r}")
    buckets = tuple(CurrencyBucket(currency=ccy, **acc[ccy])
                    for ccy in sorted(acc))
    return PartnerStatement(
        statement_id=_statement_id(tenant, partner_ref, period_start,
                                   period_end, lines),
        tenant=tenant, partner_ref=partner_ref,
        period_start=period_start, period_end=period_end,
        buckets=buckets, unpriced_lines=tuple(unpriced),
        line_count=len(lines))


def _fmt(minor: int, currency: str) -> str:
    return f"{minor / 100:,.2f} {currency}"


def render_markdown(stmt: PartnerStatement) -> str:
    """Human-readable statement for ops review / partner email. Markdown so
    the bench layer can drop it straight into a Frappe Email or Print view."""
    out = [
        f"# Affiliate Settlement Statement `{stmt.statement_id}`",
        "",
        f"- **Tenant:** {stmt.tenant}",
        f"- **Partner:** {stmt.partner_ref}",
        f"- **Period:** {stmt.period_start:%Y-%m-%d %H:%M}Z → "
        f"{stmt.period_end:%Y-%m-%d %H:%M}Z",
        f"- **Lines:** {stmt.line_count} "
        f"({len(stmt.unpriced_lines)} per-booking-quote, excluded from totals)",
        "",
    ]
    if not stmt.buckets:
        out.append("_No priced settlements in this period._")
    for b in stmt.buckets:
        out += [
            f"## {b.currency}",
            "",
            "| Direction | Jobs | Gross | Partner share | Operator share |",
            "|---|---:|---:|---:|---:|",
            f"| Farm-out (we owe partner) | {b.farm_out_count} | "
            f"{_fmt(b.farm_out_gross_minor, b.currency)} | "
            f"{_fmt(b.farm_out_partner_minor, b.currency)} | "
            f"{_fmt(b.farm_out_operator_minor, b.currency)} |",
            f"| Farm-in (partner owes us) | {b.farm_in_count} | "
            f"{_fmt(b.farm_in_gross_minor, b.currency)} | "
            f"{_fmt(b.farm_in_originator_minor, b.currency)} | "
            f"{_fmt(b.farm_in_our_minor, b.currency)} |",
            "",
            f"**Net ({b.currency}): {_fmt(abs(b.net_minor), b.currency)} "
            f"{'partner owes us' if b.net_minor >= 0 else 'we owe partner'}**",
            "",
        ]
    if stmt.unpriced_lines:
        out.append("## Per-booking-quote lines (settle manually)")
        out += [f"- `{r}`" for r in stmt.unpriced_lines]
        out.append("")
    out.append(f"_Statement engine {stmt.version}. Currencies are never "
               "blended or converted._")
    return "\n".join(out)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
