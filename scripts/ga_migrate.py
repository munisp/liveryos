#!/usr/bin/env python3
"""ga_migrate.py — GA tenant cutover, end to end, one command.

CSV export → stage (idempotent, quarantine) → load (Livery Ride + draft
Sales Order through the legal transition graph) → summary. Safe to re-run:
unchanged reservations are skipped at staging; already-loaded reservations
are skipped at load. Nothing is ever converted between currencies and no
price is ever invented.

Usage (bench):
    bench --site <site> execute livery_core.migration.cli:main \\
        --kwargs '{"csv": "ga_export.csv", "tenant": "lisboa_prime",
                   "tenant_currency": "EUR", "service_item": "LIV-SVC-001"}'

Usage (offline rehearsal, no bench — in-memory fake bench):
    python3 scripts/ga_migrate.py ga_export.csv lisboa_prime EUR LIV-SVC-001
    python3 scripts/ga_migrate.py --synthetic 1000 lisboa_prime EUR LIV-SVC-001
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))

from livery_core.migration.pipeline import stage_import, delta_summary  # noqa: E402
from livery_core.migration.load import load_batch, load_summary  # noqa: E402
from livery_core.migration.rehearsal import synthetic_ga_export  # noqa: E402


def run(rows: list[dict], tenant: str, tenant_currency: str,
        service_item: str, *, seen_hashes: dict | None = None,
        fr=None) -> dict:
    batch, records = stage_import(rows, tenant, "ga_csv_export",
                                  seen_hashes=seen_hashes)
    report = load_batch(batch, records, tenant=tenant,
                        tenant_currency=tenant_currency,
                        service_item=service_item, fr=fr)
    return {
        "batch": {"id": batch.batch_id, "rows": batch.row_count,
                  "new": batch.new, "changed": batch.changed,
                  "unchanged": batch.unchanged, "imported": batch.imported,
                  "quarantined": batch.quarantined,
                  "checksum": batch.checksum},
        "load": {"created": report.created,
                 "skipped_existing": report.skipped_existing,
                 "skipped_quarantined": report.skipped_quarantined,
                 "errors": [vars(e) for e in report.errors][:50],
                 "clean": report.ok},
        "summary": load_summary([report]),
    }


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "--synthetic":
        n = int(argv[2]) if len(argv) > 2 else 1000
        tenant, ccy, item = argv[3], argv[4], argv[5]
        rows = synthetic_ga_export(n_bookings=n)
        fr = _fake_bench()
    else:
        if len(argv) != 5:
            print(__doc__)
            return 2
        csv_path, tenant, ccy, item = argv[1:5]
        with open(csv_path, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        fr = _fake_bench()
    out = run(rows, tenant, ccy, item, fr=fr)
    print(json.dumps(out, indent=2, default=str))
    return 0 if out["load"]["clean"] else 1


def _fake_bench():
    """Offline rehearsal runs against the in-memory fake bench; on a real
    bench, `fr=None` binds the real frappe module instead."""
    try:
        import fake_frappe
        return fake_frappe.make_frappe()
    except ImportError:
        return None


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
