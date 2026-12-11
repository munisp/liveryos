"""Cutover rehearsal harness (Phase AO-1).

Gate 1 and the cutover go/no-go are document-driven today; this module
makes them EXECUTABLE against any GA-shaped export — synthetic in tests,
a real tenant export at Gate 1. One call rehearses the whole Ch. 8 flow:

    export rows
      -> export_completeness scorecard (the phase0 checklist, as code)
      -> stage_import batch 1 (full) -> provenance + quarantine
      -> stage_import batch 2 (re-import) -> idempotency proof
      -> stage_import batch 3 (delta) -> change velocity for window sizing
      -> reconcile_bookings per parallel-run night -> clean-nights verdict

The verdict is a go/no-go dict with every check named — a rehearsal that
passes silently is worthless; this one says WHAT passed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

from ..adapters.transition.ga_adapter import (GA_CSV_COLUMNS,
                                              CanonicalBooking,
                                              CsvExportSource)
from .pipeline import (ImportBatch, booking_content_hash, delta_summary,
                       stage_import)
from .reconcile import ReconReport, reconcile_bookings


# --- export completeness (docs/phase0/export-completeness-checklist.md) -----

def export_completeness(rows: list[dict]) -> dict:
    """The checklist as executable checks. Every GA_CSV_COLUMNS canonical
    field must resolve on >=1 alias across the header; reservation id and
    pickup datetime coverage must be 100% (a row without either is
    unmigratable); price coverage is reported, not gated (unpriced
    historical rows migrate with quoted_minor=None)."""
    if not rows:
        return {"score": 0, "checks": {}, "verdict": "FAIL",
                "reason": "empty export"}
    header = {k.strip().lower() for r in rows[:5] for k in r.keys()}
    checks = {}
    for canonical, aliases in GA_CSV_COLUMNS.items():
        hit = next((a for a in aliases if a in header), None)
        checks[f"column:{canonical}"] = bool(hit)

    def cov(field):
        vals = 0
        for r in rows:
            lowered = {k.strip().lower(): str(v).strip() for k, v in r.items()}
            if any(lowered.get(a) for a in GA_CSV_COLUMNS[field]):
                vals += 1
        return vals / len(rows)

    checks["coverage:reservation_ids"] = cov("reservation") == 1.0
    checks["coverage:pickup_datetimes"] = cov("pickup_at") == 1.0
    price_cov = cov("price")
    score = sum(1 for v in checks.values() if v) / len(checks)
    verdict = "PASS" if all(checks.values()) else \
              ("PASS_WITH_GAPS" if checks["coverage:reservation_ids"]
               and checks["coverage:pickup_datetimes"] else "FAIL")
    return {"score": round(score, 3), "checks": checks,
            "price_coverage": round(price_cov, 3), "verdict": verdict}


# --- synthetic export (tests + tenant demos) ---------------------------------

def synthetic_ga_rows(n: int = 40, *, tenant_currency: str = "EUR",
                      plant_quirks: bool = True) -> list[dict]:
    """Deterministic GA-shaped rows. With plant_quirks, includes the row
    shapes Gate 1 must prove it can survive: one European-format money
    value (ambiguous -> quarantine), one unmapped status (-> quarantine),
    one missing price (-> migrates with quoted_minor=None)."""
    rows = []
    for i in range(1, n + 1):
        rows.append({
            "Res No": f"GA-{i:05d}",
            "Account": f"Hotel Lisboa {i % 7}",
            "Passenger": f"Passenger {i}",
            "Date/Time": f"12/{(i % 28) + 1:02d}/2026 09:30",
            "Pickup": f"R. Augusta {i}, Lisboa",
            "Dropoff": "Aeroporto Humberto Delgado",
            "Vehicle Type": "sedan" if i % 3 else "suv",
            "Status": "Completed" if i % 4 else "Confirmed",
            "Total": f"€{24.5 + i:.2f}",
            "Ccy": tenant_currency,
        })
    if plant_quirks and n >= 6:
        rows[2]["Total"] = "1.234,56"          # European format -> quarantine
        rows[4]["Status"] = "Frobnicate"       # unmapped -> quarantine
        rows[5]["Total"] = ""                  # unpriced historical -> OK
    return rows


# --- the rehearsal -----------------------------------------------------------

@dataclass
class RehearsalResult:
    tenant: str
    completeness: dict
    batches: list = field(default_factory=list)      # ImportBatch
    reports: list = field(default_factory=list)      # ReconReport
    delta: dict = field(default_factory=dict)
    clean_nights: int = 0
    checks: dict = field(default_factory=dict)

    @property
    def verdict(self) -> str:
        return "GO" if all(self.checks.values()) else "NO-GO"


def run_rehearsal(rows_full: list[dict], rows_delta: list[dict], *,
                  tenant: str, native_bookings: Optional[list] = None,
                  clean_nights_required: int = 7,
                  simulate_nights: int = 7) -> RehearsalResult:
    """Dress-rehearsal of the whole cutover. rows_delta = the NEXT export
    (same rows plus realistic drift); native_bookings = bookings created
    in LiveryOS during parallel run (missing_in_ga — must NOT fail)."""
    # 1. export completeness scorecard
    completeness = export_completeness(rows_full)
    res = RehearsalResult(tenant=tenant, completeness=completeness)
    res.checks["export_completeness"] = res.completeness["verdict"] in (
        "PASS", "PASS_WITH_GAPS")

    # 2. full import
    b1, recs1 = stage_import(rows_full, tenant, "rehearsal-full")
    res.batches.append(b1)
    res.checks["full_import_succeeded"] = b1.imported > 0
    res.checks["quarantine_not_silent"] = all(
        r.error for r in recs1 if r.status == "quarantined")

    # 3. idempotent re-import of the SAME export
    seen = {r.external_id: r.content_hash for r in recs1 if r.canonical}
    b2, recs2 = stage_import(rows_full, tenant, "rehearsal-reimport",
                             seen_hashes=seen)
    res.batches.append(b2)
    res.checks["reimport_idempotent"] = (
        b2.new == 0 and b2.changed == 0 and len(recs2) == b2.quarantined)

    # 4. delta import (next-day export)
    b3, recs3 = stage_import(rows_delta, tenant, "rehearsal-delta",
                             seen_hashes=seen)
    res.batches.append(b3)
    res.delta = delta_summary(res.batches)
    res.checks["delta_detected"] = b3.new + b3.changed > 0

    # 5. parallel-run nights: reconcile GA side vs Livery side.
    # The livery side = imported canonicals + native bookings.
    # Delta CHANGED rows keep their original (full-import) canonical on the
    # Livery side: money drift on GA's part must surface as money_mismatch,
    # not be silently re-imported. Only genuinely NEW delta rows join.
    livery_side = [r.canonical for r in recs1 if r.canonical] + \
        [r.canonical for r in recs3 if r.canonical and r.external_id not in seen] + \
        list(native_bookings or [])
    ga_side = CsvExportSource().import_rows(rows_delta).bookings
    night0 = date(2026, 12, 11)
    for n in range(simulate_nights):
        rep = reconcile_bookings(ga_side, livery_side, tenant,
                                 night0 + timedelta(days=n))
        res.reports.append(rep)
    res.clean_nights = sum(1 for r in res.reports if r.clean)
    res.checks["clean_nights"] = res.clean_nights >= clean_nights_required
    res.checks["no_money_mismatch"] = not any(
        r.by_kind("money_mismatch") for r in res.reports)
    res.checks["no_missing_in_livery"] = not any(
        r.by_kind("missing_in_livery") for r in res.reports)
    return res
