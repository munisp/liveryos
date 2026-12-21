"""Multi-tenant projection export (Phase 112) — LiveryOS → CE lakehouse.

The profitability projections (bi/sql/020) are TENANT-GENERIC platform
infrastructure: every projection row carries its tenant key, and this
exporter refuses to emit a row without one. There is no DDPortugal-only
path — DDPortugal is simply the first tenant whose rows flow through.

Feed format "liveryos-contribution-feed/1" (contract:
contracts/ce-liveryos/contribution_projection_feed.schema.json in
concierge-engine):
- rows are validated against the billing-close projection schema
  (PROJECTION_COLUMNS);
- rows are grouped per tenant with a per-tenant sha256 chunk hash, so a
  consumer can verify each tenant's slice independently;
- deterministic: same rows in → byte-identical feed out.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from .profitability.close import PROJECTION_COLUMNS


class FeedError(ValueError):
    pass


FORMAT = "liveryos-contribution-feed/1"


def export_contributions(rows: list[dict], *,
                         generated_at: datetime) -> dict:
    if generated_at.tzinfo is None:
        raise FeedError("generated_at must be timezone-aware")
    if not rows:
        raise FeedError("empty export — emit an empty tenants list "
                        "explicitly instead of pretending data exists")
    by_tenant: dict[str, list[dict]] = {}
    for row in rows:
        missing = [c for c in PROJECTION_COLUMNS if c not in row]
        if missing:
            raise FeedError(
                f"projection row for booking "
                f"{row.get('booking_ref', '?')!r} missing columns {missing}")
        tenant = row.get("tenant") or ""
        if not tenant:
            raise FeedError(
                f"projection row {row.get('booking_ref', '?')!r} has no "
                "tenant key — projections are tenant-keyed by design")
        by_tenant.setdefault(tenant, []).append(
            {c: row[c] for c in PROJECTION_COLUMNS})
    tenants = []
    for tenant in sorted(by_tenant):
        chunk = sorted(by_tenant[tenant],
                       key=lambda r: r["booking_ref"])
        tenants.append({
            "tenant": tenant,
            "rows": len(chunk),
            "sha256": hashlib.sha256(
                json.dumps(chunk, sort_keys=True).encode()).hexdigest(),
            "bookings": chunk,
        })
    return {"format": FORMAT,
            "generated_at": generated_at.replace(
                microsecond=0).isoformat(),
            "tenants": tenants}
