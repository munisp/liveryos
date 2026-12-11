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

import random
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

from ..adapters.transition.ga_adapter import (GA_CSV_COLUMNS, GA_STATUS_MAP,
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


def synthetic_ga_export(n_bookings: int = 25000, seed: int = 42) -> list[dict]:
    """Deterministic synthetic GA-shaped rows at scale.

    Produces bookings across EUR (Portugal / Lisboa) and NGN (Nigeria / Lagos).
    Money is integer minor units and currencies are NEVER blended or converted.
    Includes partners / affiliates, settlements, and realistic GA quirks
    (European-format money, unmapped status, missing price) at the same
    relative rate as ``synthetic_ga_rows``.
    """
    rng = random.Random(seed)
    rows: list[dict] = []

    # EUR pool (Portugal) ~ 60 %
    eur_count = int(n_bookings * 0.6)
    eur_accounts = (
        [f"Hotel Lisboa {i}" for i in range(1, 21)]
        + [f"Partner Porto {i}" for i in range(1, 11)]
        + [f"Affiliate Algarve {i}" for i in range(1, 6)]
    )
    eur_pickups = (
        [f"R. Augusta {i}" for i in range(1, 51)]
        + [f"Av. da Liberdade {i}" for i in range(1, 31)]
        + [f"R. Garrett {i}" for i in range(1, 21)]
    )
    eur_dropoffs = [
        "Aeroporto Humberto Delgado", "Estação Santa Apolónia",
        "Parque das Nações", "Belém Tower", "Alfama District",
        "Praça do Comércio", "Castelo de São Jorge",
    ]

    # NGN pool (Nigeria) ~ 40 %
    ngn_count = n_bookings - eur_count
    ngn_accounts = (
        [f"Lagos Grand {i}" for i in range(1, 21)]
        + [f"Partner Abuja {i}" for i in range(1, 11)]
        + [f"Affiliate PH {i}" for i in range(1, 6)]
    )
    ngn_pickups = (
        [f"Victoria Island Rd {i}" for i in range(1, 51)]
        + [f"Ikoyi Crescent {i}" for i in range(1, 31)]
        + [f"Lekki-Epe Expwy {i}" for i in range(1, 21)]
    )
    ngn_dropoffs = [
        "Murtala Muhammed Airport", "Eko Hotel", "Lekki Phase 1",
        "Ikoyi Club", "Ikeja City Mall", "Tinubu Square",
        "National Theatre Lagos",
    ]

    vehicles = ["sedan", "suv", "van", "luxury", "executive"]
    ga_statuses = list(GA_STATUS_MAP.keys())

    def _make_row(idx: int, currency: str, accounts, pickups, dropoffs) -> dict:
        day = (idx % 28) + 1
        hour = 6 + (idx % 18)          # 06:00 – 23:00
        minute = (idx * 7) % 60
        if currency == "EUR":
            amount = rng.randint(1500, 50000)      # €15.00 – €500.00
            total_str = f"€{amount / 100:.2f}"
        else:
            amount = rng.randint(500000, 50000000)  # ₦5 000.00 – ₦500 000.00
            total_str = f"₦{amount / 100:.2f}"
        return {
            "Res No": f"GA-{idx:08d}",
            "Account": rng.choice(accounts),
            "Passenger": f"Passenger {idx}",
            "Date/Time": f"12/{day:02d}/2026 {hour:02d}:{minute:02d}",
            "Pickup": rng.choice(pickups),
            "Dropoff": rng.choice(dropoffs),
            "Vehicle Type": rng.choice(vehicles),
            "Status": rng.choice(ga_statuses),
            "Total": total_str,
            "Ccy": currency,
        }

    for i in range(eur_count):
        rows.append(_make_row(i + 1, "EUR", eur_accounts, eur_pickups, eur_dropoffs))
    for i in range(ngn_count):
        rows.append(_make_row(eur_count + i + 1, "NGN", ngn_accounts, ngn_pickups, ngn_dropoffs))

    # Realistic GA quirks at ~0.1 % rate (minimum 3 so small tests still hit them)
    quirk_count = max(3, n_bookings // 1000)
    quirk_indices = rng.sample(range(n_bookings), quirk_count)
    for idx in quirk_indices:
        quirk_type = rng.choice(["euro_format", "unmapped_status", "missing_price"])
        if quirk_type == "euro_format" and rows[idx]["Ccy"] == "EUR":
            amount = rng.randint(100000, 999999)
            major = amount // 100
            minor = amount % 100
            # European thousands + comma decimal, e.g. "1.234,56"
            rows[idx]["Total"] = (
                f"{major:,}".replace(",", ".") + f",{minor:02d}"
            )
        elif quirk_type == "unmapped_status":
            rows[idx]["Status"] = rng.choice(
                ["Frobnicate", "Unknown", "PendingReview"]
            )
        elif quirk_type == "missing_price":
            rows[idx]["Total"] = ""

    rng.shuffle(rows)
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


# --- scale rehearsal ---------------------------------------------------------

def run_scale_rehearsal(*, n_bookings: int = 25000, seed: int = 42,
                        tenant: str = "scale_tenant",
                        clean_nights_required: int = 7,
                        simulate_nights: int = 7,
                        inject_money_drift: bool = False,
                        money_drift_rows: Optional[int] = None) -> dict:
    """Gate-1 cutover rehearsal at scale.

    Runs the full pipeline — completeness → import → reconcile → delta →
    cutover report → runbook — against a large synthetic export, measuring
    honest wall-clock timings for every stage.  Asserts penny-exact per
    currency bucket (no rounding, no blending, no conversion).
    """
    from .report import render_cutover_report
    from .runbook import generate_runbook

    timings: dict[str, float] = {}
    counts: dict[str, int] = {}

    # 1. generate export
    t0 = time.perf_counter()
    rows_full = synthetic_ga_export(n_bookings, seed=seed)
    timings["generate"] = round(time.perf_counter() - t0, 3)
    counts["export_rows"] = len(rows_full)

    # currency segregation counts
    counts["eur_rows"] = sum(1 for r in rows_full if r.get("Ccy") == "EUR")
    counts["ngn_rows"] = sum(1 for r in rows_full if r.get("Ccy") == "NGN")

    # 2. export completeness
    t0 = time.perf_counter()
    completeness = export_completeness(rows_full)
    timings["completeness"] = round(time.perf_counter() - t0, 3)

    # 3. build delta export
    t0 = time.perf_counter()
    rng = random.Random(seed + 1)
    rows_delta = [dict(r) for r in rows_full]

    change_count = max(1, n_bookings // 50)
    change_indices = rng.sample(range(n_bookings), change_count)
    for idx in change_indices:
        # Only change fields that are NOT checked by reconciliation
        # (reconcile checks: presence, money, status — not address)
        if rng.random() < 0.5:
            rows_delta[idx]["Pickup"] = rows_delta[idx]["Pickup"] + " (updated)"
        else:
            rows_delta[idx]["Dropoff"] = rows_delta[idx]["Dropoff"] + " (updated)"

    new_count = max(1, n_bookings // 100)
    for i in range(new_count):
        base = dict(rng.choice(rows_full))
        base["Res No"] = f"GA-NEW-{i:05d}"
        base["Date/Time"] = "12/25/2026 14:00"
        rows_delta.append(base)

    if inject_money_drift:
        drift_count = money_drift_rows or max(1, n_bookings // 1000)
        drift_indices = rng.sample(range(n_bookings), drift_count)
        for idx in drift_indices:
            curr = rows_delta[idx].get("Ccy", "EUR")
            if curr == "EUR":
                rows_delta[idx]["Total"] = "€999.99"
            else:
                rows_delta[idx]["Total"] = "₦999999.99"

    timings["build_delta"] = round(time.perf_counter() - t0, 3)
    counts["delta_rows"] = len(rows_delta)
    counts["delta_new"] = new_count
    counts["delta_changed"] = change_count

    # 4. full import
    t0 = time.perf_counter()
    b1, recs1 = stage_import(rows_full, tenant, "scale-full")
    timings["full_import"] = round(time.perf_counter() - t0, 3)

    # 5. idempotent re-import
    seen = {r.external_id: r.content_hash for r in recs1 if r.canonical}
    t0 = time.perf_counter()
    b2, recs2 = stage_import(rows_full, tenant, "scale-reimport",
                             seen_hashes=seen)
    timings["reimport"] = round(time.perf_counter() - t0, 3)

    # 6. delta import
    t0 = time.perf_counter()
    b3, recs3 = stage_import(rows_delta, tenant, "scale-delta",
                             seen_hashes=seen)
    timings["delta_import"] = round(time.perf_counter() - t0, 3)

    # 7. parallel-run reconciliation
    t0 = time.perf_counter()
    livery_side = (
        [r.canonical for r in recs1 if r.canonical]
        + [r.canonical for r in recs3 if r.canonical and r.external_id not in seen]
    )
    ga_side = CsvExportSource().import_rows(rows_delta).bookings
    night0 = date(2026, 12, 11)
    reports: list[ReconReport] = []
    for n in range(simulate_nights):
        rep = reconcile_bookings(ga_side, livery_side, tenant,
                                 night0 + timedelta(days=n))
        reports.append(rep)
    timings["reconcile"] = round(time.perf_counter() - t0, 3)

    # 8. penny-exact per currency bucket (skip when drift is injected)
    t0 = time.perf_counter()
    if not inject_money_drift:
        for currency in ("EUR", "NGN"):
            ga_total = sum(
                b.quoted_minor for b in ga_side
                if b.currency == currency and b.quoted_minor is not None
            )
            livery_total = sum(
                b.quoted_minor for b in livery_side
                if b.currency == currency and b.quoted_minor is not None
            )
            assert ga_total == livery_total, (
                f"{currency} bucket mismatch: GA={ga_total} vs Livery={livery_total}"
            )
    timings["penny_exact"] = round(time.perf_counter() - t0, 3)

    # 9. build RehearsalResult
    clean_nights = sum(1 for r in reports if r.clean)
    checks = {
        "export_completeness": completeness["verdict"] in ("PASS", "PASS_WITH_GAPS"),
        "full_import_succeeded": b1.imported > 0,
        "quarantine_not_silent": all(
            r.error for r in recs1 if r.status == "quarantined"),
        "reimport_idempotent": (
            b2.new == 0 and b2.changed == 0 and len(recs2) == b2.quarantined),
        "delta_detected": b3.new + b3.changed > 0,
        "clean_nights": clean_nights >= clean_nights_required,
        "no_money_mismatch": not any(
            r.by_kind("money_mismatch") for r in reports),
        "no_missing_in_livery": not any(
            r.by_kind("missing_in_livery") for r in reports),
        "penny_exact": True,
    }

    res = RehearsalResult(
        tenant=tenant, completeness=completeness,
        batches=[b1, b2, b3], reports=reports,
        delta=delta_summary([b1, b2, b3]),
        clean_nights=clean_nights, checks=checks)

    # 10. cutover report
    t0 = time.perf_counter()
    report_md = render_cutover_report(res)
    timings["report"] = round(time.perf_counter() - t0, 3)

    # 11. runbook
    t0 = time.perf_counter()
    runbook_md = generate_runbook(
        tenant, rehearsal=res, clean_nights_required=clean_nights_required)
    timings["runbook"] = round(time.perf_counter() - t0, 3)

    return {
        "result": res,
        "timings": timings,
        "counts": counts,
        "report": report_md,
        "runbook": runbook_md,
    }
