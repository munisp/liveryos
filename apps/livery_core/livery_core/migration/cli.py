"""Bench entrypoint for the GA migration load path.

    bench --site <site> execute livery_core.migration.cli:main \\
        --kwargs '{"csv": "ga_export.csv", "tenant": "acme_lisboa",
                   "tenant_currency": "EUR", "service_item": "LIV-SVC-001"}'

Binds the real frappe module (running inside a bench process) and prints
the same JSON summary as scripts/ga_migrate.py. Non-zero exit on any load
error so CI/runbook automation can gate on it.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

# Reuse the runner from the script without duplicating logic.
sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))


def main(csv: str, tenant: str, tenant_currency: str, service_item: str,
         seen_hashes_json: str | None = None) -> dict:
    import frappe  # noqa: F401 — real bench module
    import ga_migrate

    with open(csv, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    seen = json.loads(seen_hashes_json) if seen_hashes_json else None
    out = ga_migrate.run(rows, tenant, tenant_currency, service_item,
                         seen_hashes=seen)  # fr=None → real frappe
    print(json.dumps(out, indent=2, default=str))
    if not out["load"]["clean"]:
        raise SystemExit(1)
    return out
