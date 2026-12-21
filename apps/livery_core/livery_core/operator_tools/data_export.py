"""Tenant data export pack (Phase 100) — DDPortugal BRD NFR-11.

"DDPortugal can export its data in documented, usable formats without
unreasonable vendor dependency."

Produces a self-describing export: one CSV per entity plus a
manifest.json documenting every file (entity, columns, row count,
sha256). Deterministic: same rows in → same files out, so an accountant
can diff two exports. No proprietary formats anywhere.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import datetime, timezone


class ExportError(ValueError):
    pass


def _csv(rows: list[dict]) -> tuple[str, list[str]]:
    if not rows:
        raise ExportError("empty entity — export the schema via "
                          "export_schema() instead of inventing columns")
    cols = sorted({k for r in rows for k in r})
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
    w.writeheader()
    for r in sorted(rows, key=lambda x: json.dumps(x, sort_keys=True)):
        w.writerow({c: r.get(c, "") for c in cols})
    return buf.getvalue(), cols


class DataExporter:
    def __init__(self, *, tenant: str):
        if not tenant:
            raise ExportError("tenant required")
        self.tenant = tenant
        self._files: dict[str, tuple[str, list[str], int]] = {}

    def add(self, entity: str, rows: list[dict]) -> None:
        if not entity or "/" in entity:
            raise ExportError(f"bad entity name {entity!r}")
        text, cols = _csv(rows)
        self._files[f"{entity}.csv"] = (text, cols, len(rows))

    def finalize(self, *, at: datetime | None = None) -> dict:
        """Returns {"files": {name: text}, "manifest": dict}."""
        if not self._files:
            raise ExportError("nothing to export")
        at = (at or datetime.now(timezone.utc)).replace(microsecond=0)
        manifest = {
            "tenant": self.tenant,
            "generated_at": at.isoformat(),
            "format": "liveryos-export/1",
            "files": [
                {"file": name,
                 "columns": cols,
                 "rows": n,
                 "sha256": hashlib.sha256(text.encode()).hexdigest()}
                for name, (text, cols, n) in sorted(self._files.items())
            ],
        }
        files = {name: text
                 for name, (text, _, _) in sorted(self._files.items())}
        files["manifest.json"] = json.dumps(manifest, indent=2,
                                            sort_keys=True) + "\n"
        return {"files": files, "manifest": manifest}
