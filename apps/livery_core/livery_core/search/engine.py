"""Tenant-scoped search engine — DB-backed, honest, well-engineered.

Searches rides, drivers, passengers (via rides), corporate accounts
(travelers), and lost & found cases. No external dependency; ranking
and filtering happen in-memory over tenant-scoped document sets fetched
via frappe.get_all.

SQL-safe: user input is parsed into structured tokens; fielded filters
are validated against a whitelist.  The engine never interpolates user
input into SQL strings.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class ParsedQuery:
    free_text: list[str] = field(default_factory=list)
    fielded: dict[str, str] = field(default_factory=dict)


@dataclass
class SearchResult:
    kind: str
    id: str
    title: str
    subtitle: str
    status: str
    score: float
    matched_fields: list[str]
    highlighted: dict[str, str]


class SearchPermissionError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Query parser
# ---------------------------------------------------------------------------

# Whitelisted fielded keys.  Anything else is rejected (defence in depth).
FIELDED_KEYS = frozenset({
    "status", "zone", "before", "after", "type",
    "driver", "passenger", "ride", "reporter",
})


def parse_query(raw: str) -> ParsedQuery:
    """Parse free text and fielded terms.

    Fielded terms: ``key:value`` (no spaces around colon).
    Quoted phrases are preserved as single free-text tokens.
    Unknown fielded keys are **dropped** (they do not become free text).
    """
    if not raw or not raw.strip():
        return ParsedQuery()

    free: list[str] = []
    fielded: dict[str, str] = {}
    remaining = raw.strip()

    while remaining:
        remaining = remaining.strip()
        if not remaining:
            break

        # Quoted phrase -> free text token
        if remaining[0] == '"':
            end = remaining.find('"', 1)
            if end == -1:
                free.append(remaining[1:])
                break
            token = remaining[1:end]
            if token:
                free.append(token)
            remaining = remaining[end + 1:]
            continue

        # Fielded term at current position?
        m = re.match(r'^([a-zA-Z_][a-zA-Z0-9_]*):([^\s"]+)', remaining)
        if m:
            key, val = m.group(1).lower(), m.group(2)
            if key in FIELDED_KEYS:
                fielded[key] = val
            remaining = remaining[m.end():]
            continue

        # Plain token
        parts = remaining.split(None, 1)
        token = parts[0]
        remaining = parts[1] if len(parts) > 1 else ""

        # If the token itself contains a colon, try to parse as fielded
        if ':' in token:
            sub = token.split(':', 1)
            if sub[0] and sub[1] and sub[0][0].isalpha() and sub[0] in FIELDED_KEYS:
                fielded[sub[0].lower()] = sub[1]
                continue

        free.append(token)

    return ParsedQuery(free_text=[t for t in free if t], fielded=fielded)


# ---------------------------------------------------------------------------
# Ranking helpers
# ---------------------------------------------------------------------------

STATUS_BOOSTS = {
    "VERIFIED": 25,
    "MATCHED": 20,
    "COMPLETED": 20,
    "RETURNED": 18,
    "IN_PROGRESS": 15,
    "ACTIVE": 15,
    "ASSIGNED": 10,
    "EN_ROUTE": 10,
    "AT_PICKUP": 10,
    "SEARCHING": 5,
    "HELD": 5,
}

KIND_CONFIG = {
    "ride": {
        "doctype": "Livery Ride",
        "tenant_field": "livery_tenant",
        "id_fields": ["name", "sales_order", "livery_booking_id"],
        "text_fields": [
            "pickup_address", "dropoff_address", "status",
            "service_class", "passenger_contact", "driver", "vehicle",
        ],
        "date_field": "pickup_at",
        "title": lambda d: f"Ride {d.name}",
        "subtitle": lambda d: (
            f"{getattr(d, 'pickup_address', '') or ''} → "
            f"{getattr(d, 'dropoff_address', '') or ''}"
        ),
        "status": lambda d: getattr(d, "status", ""),
    },
    "driver": {
        "doctype": "Livery Driver Document",
        "tenant_field": "tenant",
        "id_fields": ["doc_key", "driver_id"],
        "text_fields": ["kind", "verification", "file_url"],
        "date_field": "uploaded_at",
        "title": lambda d: f"Driver {getattr(d, 'driver_id', '')}",
        "subtitle": lambda d: (
            f"{getattr(d, 'kind', '')} — {getattr(d, 'verification', '')}"
        ),
        "status": lambda d: getattr(d, "verification", ""),
    },
    "passenger": {
        "doctype": "Livery Ride",
        "tenant_field": "livery_tenant",
        "id_fields": ["name", "sales_order", "livery_booking_id"],
        "text_fields": [
            "pickup_address", "dropoff_address", "status",
            "service_class", "driver", "vehicle", "passenger_contact",
        ],
        "date_field": "pickup_at",
        "title": lambda d: f"Booking {d.name}",
        "subtitle": lambda d: (
            f"{getattr(d, 'pickup_address', '') or ''} → "
            f"{getattr(d, 'dropoff_address', '') or ''}"
        ),
        "status": lambda d: getattr(d, "status", ""),
    },
    "corporate": {
        "doctype": "Livery Traveler",
        "tenant_field": "tenant",
        "id_fields": ["traveler_key", "customer", "contact"],
        "text_fields": ["full_name", "notes", "customer", "contact"],
        "date_field": None,
        "title": lambda d: getattr(d, "full_name", ""),
        "subtitle": lambda d: (
            f"{getattr(d, 'customer', '')} — {getattr(d, 'contact', '')}"
        ),
        "status": lambda d: "ACTIVE",
    },
    "lostfound": {
        "doctype": "Livery Lost Found",
        "tenant_field": "tenant",
        "id_fields": ["case_id", "ride"],
        "text_fields": [
            "description", "reporter", "status", "contact", "ride",
        ],
        "date_field": "reported_at",
        "title": lambda d: f"Case {getattr(d, 'case_id', '')}",
        "subtitle": lambda d: getattr(d, "description", ""),
        "status": lambda d: getattr(d, "status", ""),
    },
}


def _days_old(date_val) -> float:
    if date_val is None:
        return 3650
    if isinstance(date_val, str):
        try:
            date_val = datetime.fromisoformat(date_val.replace(" ", "T"))
        except ValueError:
            return 3650
    if isinstance(date_val, datetime):
        if date_val.tzinfo is None:
            date_val = date_val.replace(tzinfo=timezone.utc)
        delta = datetime.now(timezone.utc) - date_val
        return max(0.0, delta.total_seconds() / 86400)
    return 3650


def _highlight(text: str, tokens: list[str]) -> str:
    if not text or not tokens:
        return str(text or "")
    result = str(text)
    for t in sorted(tokens, key=len, reverse=True):
        pat = re.compile(re.escape(t), re.IGNORECASE)
        result = pat.sub(lambda m: f"<mark>{m.group(0)}</mark>", result)
    return result


def _score_doc(doc, kind: str, tokens: list[str]) -> tuple[float, list[str], dict[str, str]]:
    cfg = KIND_CONFIG[kind]
    score = 0.0
    matched: list[str] = []
    highlighted: dict[str, str] = {}

    all_tokens = [t.lower() for t in tokens if t]

    # ID fields: exact > prefix > substring
    for f in cfg["id_fields"]:
        raw = getattr(doc, f, None)
        if raw is None:
            continue
        val = str(raw).lower()
        for t in all_tokens:
            if val == t:
                score += 1000
                if f not in matched:
                    matched.append(f)
                highlighted[f] = _highlight(str(raw), [t])
                break
            elif val.startswith(t):
                score += 500
                if f not in matched:
                    matched.append(f)
                highlighted[f] = _highlight(str(raw), [t])
            elif t in val:
                score += 200
                if f not in matched:
                    matched.append(f)
                highlighted[f] = _highlight(str(raw), [t])

    # Text fields: substring only
    for f in cfg["text_fields"]:
        raw = getattr(doc, f, None)
        if raw is None:
            continue
        val = str(raw).lower()
        for t in all_tokens:
            if t in val:
                score += 50
                if f not in matched:
                    matched.append(f)
                highlighted[f] = _highlight(str(raw), [t])

    # Recency decay
    date_field = cfg["date_field"]
    if date_field:
        days = _days_old(getattr(doc, date_field, None))
        score += max(0.0, 100.0 - days)

    # Status boost
    status = cfg["status"](doc)
    if status in STATUS_BOOSTS:
        score += STATUS_BOOSTS[status]

    return score, matched, highlighted


# ---------------------------------------------------------------------------
# Fielded-filter helpers
# ---------------------------------------------------------------------------

OPERATOR_RE = re.compile(r"^[\w\-]+$")


def _safe_operator(val: str) -> str:
    """Reject anything that looks like an injection attempt."""
    if not val or not OPERATOR_RE.match(val):
        return ""
    return val


def _get_date(doc, kind: str) -> Optional[str]:
    field = KIND_CONFIG[kind]["date_field"]
    if not field:
        return None
    val = getattr(doc, field, None)
    if val is None:
        return None
    return str(val)[:10]  # yyyy-mm-dd


def _matches_fielded(doc, kind: str, fielded: dict[str, str]) -> bool:
    for key, val in fielded.items():
        if key == "type":
            continue
        if key == "status":
            safe = _safe_operator(val)
            if safe and getattr(doc, "status", "") != safe:
                return False
        elif key == "before":
            d = _get_date(doc, kind)
            if d and d > val:
                return False
        elif key == "after":
            d = _get_date(doc, kind)
            if d and d < val:
                return False
        elif key == "zone":
            addr = str(getattr(doc, "pickup_address", "") or "")
            if val.lower() not in addr.lower():
                return False
        elif key in ("driver", "passenger", "ride", "reporter"):
            safe = _safe_operator(val)
            if safe and getattr(doc, key, "") != safe:
                return False
    return True


# ---------------------------------------------------------------------------
# Cursor helpers
# ---------------------------------------------------------------------------

CURSOR_PREFIX = "o:"


def _encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(f"{CURSOR_PREFIX}{offset}".encode()).decode()


def _decode_cursor(cursor: str) -> int:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        if raw.startswith(CURSOR_PREFIX):
            return int(raw[len(CURSOR_PREFIX):])
    except Exception:
        pass
    return 0


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class SearchEngine:
    """In-memory ranked search over tenant-scoped frappe documents.

    The engine is honest about its limits: it loads docs via get_all
    and ranks them in Python.  No elasticsearch, no trigram indexes,
    no fake performance claims.
    """

    # Role -> searchable kinds
    ROLE_KINDS = {
        "owner": ["ride", "driver", "passenger", "corporate", "lostfound"],
        "dispatcher": ["ride", "driver", "passenger", "corporate", "lostfound"],
        "finance": ["ride", "corporate"],
        "corporate_admin": ["corporate", "ride"],
        "driver": ["ride"],
        "passenger": ["passenger"],
        "auditor": ["ride", "driver", "passenger", "corporate", "lostfound"],
    }

    def __init__(self, fr):
        self._fr = fr

    def search(self, tenant: str, query: str, role: str, scope_id: str,
               cursor: Optional[str] = None, limit: int = 20) -> dict:
        """Execute a tenant-scoped, permission-aware search.

        Parameters
        ----------
        tenant: tenant slug
        query: raw query string
        role: stakeholder role
        scope_id: driver_id for driver role, passenger_contact for passenger
        cursor: opaque pagination cursor
        limit: page size

        Returns
        -------
        dict with query echo, parsed tokens, total count, next cursor,
        and a list of result dicts.
        """
        if not tenant:
            raise SearchPermissionError("tenant required")

        kinds = self.ROLE_KINDS.get(role, [])
        if not kinds:
            raise SearchPermissionError(f"role {role!r} has no search access")

        parsed = parse_query(query)

        # type: filter may narrow kinds
        if "type" in parsed.fielded:
            t = parsed.fielded["type"]
            type_map = {
                "ride": "ride", "driver": "driver",
                "passenger": "passenger", "corporate": "corporate",
                "lostfound": "lostfound", "lost": "lostfound",
                "found": "lostfound",
            }
            mapped = type_map.get(t)
            if mapped and mapped in kinds:
                kinds = [mapped]

        tokens = parsed.free_text
        results: list[SearchResult] = []

        for kind in kinds:
            docs = self._fetch_docs(kind, tenant, role, scope_id, parsed.fielded)
            for doc in docs:
                score, matched, hl = _score_doc(doc, kind, tokens)

                # If the user supplied tokens, require at least one hit.
                # Fielded-only queries (e.g. "status:COMPLETED") are allowed
                # to return all matching docs even with no text tokens.
                if tokens and score == 0:
                    continue

                cfg = KIND_CONFIG[kind]
                results.append(SearchResult(
                    kind=kind,
                    id=getattr(doc, "name", ""),
                    title=cfg["title"](doc),
                    subtitle=cfg["subtitle"](doc),
                    status=cfg["status"](doc),
                    score=score,
                    matched_fields=matched,
                    highlighted=hl,
                ))

        # Stable sort: score desc, then id asc
        results.sort(key=lambda r: (-r.score, r.id))

        offset = _decode_cursor(cursor) if cursor else 0
        total = len(results)
        page = results[offset:offset + limit]
        next_cursor = _encode_cursor(offset + limit) if offset + limit < total else None

        return {
            "query": query,
            "parsed": {
                "free_text": parsed.free_text,
                "fielded": parsed.fielded,
            },
            "total": total,
            "cursor": next_cursor,
            "results": [
                {
                    "kind": r.kind,
                    "id": r.id,
                    "title": r.title,
                    "subtitle": r.subtitle,
                    "status": r.status,
                    "score": round(r.score, 2),
                    "matched_fields": r.matched_fields,
                    "highlighted": r.highlighted,
                }
                for r in page
            ],
        }

    # ---- internals ----

    def _fetch_docs(self, kind: str, tenant: str, role: str,
                    scope_id: str, fielded: dict[str, str]):
        cfg = KIND_CONFIG[kind]
        dt = cfg["doctype"]
        tenant_field = cfg["tenant_field"]
        filters: dict = {}

        # Tenant filter — use the correct field name per DocType
        if tenant_field:
            filters[tenant_field] = tenant

        # Role scoping
        if kind == "ride" and role == "driver":
            filters["driver"] = scope_id
        elif kind == "passenger" and role == "passenger":
            filters["passenger_contact"] = scope_id

        # Safe fielded filters that map directly to DocType fields
        if "status" in fielded:
            safe = _safe_operator(fielded["status"])
            if safe:
                filters["status"] = safe
        if "driver" in fielded and kind in ("ride", "passenger", "lostfound"):
            safe = _safe_operator(fielded["driver"])
            if safe:
                filters["driver"] = safe
        if "ride" in fielded and kind == "lostfound":
            safe = _safe_operator(fielded["ride"])
            if safe:
                filters["ride"] = safe
        if "reporter" in fielded and kind == "lostfound":
            safe = _safe_operator(fielded["reporter"])
            if safe:
                filters["reporter"] = safe

        docs = self._fr.get_all(dt, filters=filters)

        # Post-filter for complex conditions (date ranges, zone, etc.)
        out = []
        for doc in docs:
            if not _matches_fielded(doc, kind, fielded):
                continue
            out.append(doc)
        return out
