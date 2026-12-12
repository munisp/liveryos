"""Supply-side GA migration — affiliate roster → Supplier masters
(Phase 80; completes the GA supply import alongside masters.py drivers).

GA operators migrate their affiliate/fleet network: the companies that
take farmed-out rides and the ones that farm demand in. Discipline is
identical to the driver loader:

- Find-or-create by deterministic name `GA-{tenant}-{code}` — a re-run
  after fixing a rejected row converges, never duplicates.
- `direction` is validated against the affiliate engine's vocabulary
  (farm_in | farm_out | both); anything else is QUARANTINED, because a
  wrong direction farms rides to a company that must never receive them.
- `split_pct` must parse as 0 < x <= 100 — the affiliate engine's
  split_minor() assumes it; a bad percentage is quarantined, never
  defaulted (a guessed split is a silent ledger leak).
- `currency` (optional) must be EUR or NGN — supply is never onboarded
  into a blended-currency relationship.
- The deterministic name doubles as `partner_ref` for
  affiliates.engine.Partner, so the farm-out selector can resolve a
  migrated affiliate with zero re-keying.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Optional

DIRECTIONS = ("farm_in", "farm_out", "both")
CURRENCIES = ("EUR", "NGN")


@dataclass
class SupplyRowError:
    row_no: int
    raw: dict
    error: str


@dataclass
class SupplyReport:
    tenant: str
    created: int = 0
    skipped_existing: int = 0
    quarantined: list[SupplyRowError] = field(default_factory=list)
    partners: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.quarantined


def _col(row: dict, *names: str) -> str:
    for n in names:
        v = row.get(n)
        if v is not None and str(v).strip() != "":
            return str(v).strip()
    return ""


def _split_pct(raw: str) -> Optional[Decimal]:
    """0 < x <= 100 or None when blank (quote per booking)."""
    if raw == "":
        return None
    try:
        pct = Decimal(raw)
    except InvalidOperation:
        raise ValueError(f"split_pct {raw!r} is not a number")
    if pct <= 0 or pct > 100:
        raise ValueError(f"split_pct {raw!r} outside (0, 100]")
    return pct


def import_affiliates(rows: list[dict], *, tenant: str, market: str,
                      batch_id: str = "", fr=None) -> SupplyReport:
    """Import a GA affiliate roster. Recognized columns (first match wins):
    company/name, code/ref/supplier_code, email, phone,
    direction, split_pct/split, currency."""
    if fr is None:
        from ..bench_compat import bench
        fr = bench()
    market = market.upper()
    report = SupplyReport(tenant=tenant)
    for i, row in enumerate(rows, start=2):  # row 1 = header
        try:
            name = _load_affiliate(fr, row, tenant=tenant, market=market,
                                   batch_id=batch_id, report=report)
            if name is not None:
                report.partners.append(name)
        except Exception as e:
            report.quarantined.append(
                SupplyRowError(row_no=i, raw=dict(row), error=str(e)))
    return report


def _load_affiliate(fr, row: dict, *, tenant: str, market: str,
                    batch_id: str, report: SupplyReport) -> Optional[str]:
    company = _col(row, "company", "name", "affiliate")
    if not company:
        raise ValueError("affiliate row has no company name")
    code = _col(row, "code", "ref", "supplier_code")
    if not code:
        raise ValueError(f"affiliate {company!r} has no code/ref — no "
                         "deterministic key, refusing to guess")
    direction = _col(row, "direction").lower() or "both"
    if direction not in DIRECTIONS:
        raise ValueError(
            f"direction {direction!r} not in {DIRECTIONS} — farm routing "
            "safety depends on this vocabulary")
    pct = _split_pct(_col(row, "split_pct", "split"))
    currency = _col(row, "currency").upper()
    if currency and currency not in CURRENCIES:
        raise ValueError(f"currency {currency!r} not in {CURRENCIES} — "
                         "currencies are never blended")

    name = f"GA-{tenant}-{code}"
    if fr.get_all("Supplier", filters={"name": name}, pluck="name"):
        report.skipped_existing += 1
        return None

    doc = fr.get_doc({
        "doctype": "Supplier",
        "name": name,
        "supplier_name": company,
        "supplier_group": "Services",
        "supplier_type": "Company",
        "email_id": _col(row, "email"),
        "mobile_no": _col(row, "phone"),
        "country": market,
        "livery_direction": direction,
        "livery_split_pct": str(pct) if pct is not None else None,
        "livery_currency": currency or None,
        "livery_partner_ref": name,
        "livery_market": market,
        "livery_migration_batch": batch_id,
    })
    doc.insert(ignore_permissions=True)
    report.created += 1
    return name
