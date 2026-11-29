#!/usr/bin/env python3
"""Ops CLI: calibrate Jev thresholds for a tenant from recorded decisions.

Reads jev_decision_log rows and prints the CalibrationReport. Suggestions are
ADVISORY — a human applies them to RoutingThresholds after review.

Usage:
    # from an exported JSON file (CI / dev / no DB access):
    python3 scripts/calibrate-jev.py --tenant t1 --from-json records.json

    # directly from Postgres (requires psycopg or psycopg2 at runtime):
    python3 scripts/calibrate-jev.py --tenant t1 --dsn postgresql://...

Exit codes: 0 ok | 2 usage/input error | 3 DSN driver unavailable | 4
calibration failed. It never prints a report from zero or malformed data —
it exits loudly instead.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.adapters.jev.calibrate import (  # noqa: E402
    calibrate, records_from_rows, render_report,
)

USAGE = __doc__.strip()


def load_json(path: str) -> list:
    try:
        with open(path, "r", encoding="utf-8") as f:
            rows = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        sys.exit(f"2: cannot read {path}: {e}")
    if not isinstance(rows, list):
        sys.exit("2: JSON must be a list of record objects.")
    return rows


def load_dsn(dsn: str, tenant: str) -> list:
    query = ("SELECT intent_true, intent_pred, confidence, complexity, "
             "action, outcome_ok FROM jev_decision_log WHERE tenant = %s "
             "AND intent_true <> 'unlabeled'")  # only graded truth feeds calibration
    try:
        import psycopg  # psycopg 3
        with psycopg.connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(query, (tenant,))
                cols = [d.name for d in cur.description]
                return [dict(zip(cols, row)) for row in cur.fetchall()]
    except ImportError:
        pass
    try:
        import psycopg2  # psycopg 2 fallback
        conn = psycopg2.connect(dsn)
        try:
            cur = conn.cursor()
            cur.execute(query, (tenant,))
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
        finally:
            conn.close()
    except ImportError:
        sys.exit("3: no Postgres driver — install psycopg or psycopg2, "
                 "or use --from-json instead.")


def main(argv) -> int:
    tenant = None
    source = None
    for i, arg in enumerate(argv):
        if arg == "--tenant" and i + 1 < len(argv):
            tenant = argv[i + 1]
        elif arg in ("--from-json", "--dsn") and i + 1 < len(argv):
            source = (arg, argv[i + 1])
    if not tenant or source is None:
        print(USAGE, file=sys.stderr)
        return 2

    rows = (load_json(source[1]) if source[0] == "--from-json"
            else load_dsn(source[1], tenant))
    if not rows:
        print(f"2: no rows for tenant {tenant} — calibration on zero data "
              f"would be fiction.", file=sys.stderr)
        return 2
    try:
        records = records_from_rows(rows)
        report = calibrate(records)
    except ValueError as e:
        print(f"4: {e}", file=sys.stderr)
        return 4
    print(render_report(report, tenant))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
