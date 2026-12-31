"""SQLite durability for the partner seam (Phase AJ).

The seam's weak point after Phase AI was asymmetric: CE's side folded
state into Postgres, but LiveryOS still held quotes, bookings,
idempotency keys, API keys and the outbox in process memory — a single
partner-api restart could forget an issued key, replay (or lose) an
outbox event, or orphan a booking the ops edge later tries to settle.

This module closes that with one SQLite file (stdlib sqlite3, zero new
deps — the fastest honest durable path; the store contracts are the
same Protocols the Postgres/ERPNext backends implement, so swapping
backends later touches only serve_partner_api.py).

One file, one connection, one lock. SQLite serializes writers anyway;
the lock keeps the stdlib driver honest across the WSGI/drain threads.

Tables:
    partner_quotes     (quote_id PK, tenant, intake JSON, amount_minor,
                        currency, expires_at, engine)
    partner_bookings   (booking_id PK, tenant, quote_id, correlation_id,
                        amount_minor, currency, status, created_at,
                        driver_id, vehicle_plate, invoice_id)
    idem_keys          (key PK, state, result JSON, expires_at wall-clock)
    api_keys           (key_hash PK, key_id, tenant, label, scopes JSON,
                        created_at, expires_at, revoked_at, grace_until)
    outbox_events      (event_id PK, type, tenant, payload JSON,
                        occurred_at, attempts, last_error,
                        published_at, dead_lettered_at)
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Optional

from ..adapters.outbox import OutboxRow
from ..onboarding.apikeys import ApiKey, ApiKeyError, ApiKeyStore
from .partner_flow import StoredBooking, StoredQuote

SCHEMA = """
CREATE TABLE IF NOT EXISTS partner_quotes (
    quote_id TEXT PRIMARY KEY, tenant TEXT NOT NULL, intake TEXT NOT NULL,
    amount_minor INTEGER NOT NULL, currency TEXT NOT NULL,
    expires_at TEXT NOT NULL, engine TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS partner_bookings (
    booking_id TEXT PRIMARY KEY, tenant TEXT NOT NULL,
    quote_id TEXT NOT NULL, correlation_id TEXT NOT NULL,
    amount_minor INTEGER NOT NULL, currency TEXT NOT NULL,
    status TEXT NOT NULL, created_at TEXT NOT NULL,
    driver_id TEXT, vehicle_plate TEXT, invoice_id TEXT);
CREATE TABLE IF NOT EXISTS idem_keys (
    key TEXT PRIMARY KEY, state TEXT NOT NULL, result TEXT,
    expires_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS api_keys (
    key_hash TEXT PRIMARY KEY, key_id TEXT NOT NULL, tenant TEXT NOT NULL,
    label TEXT NOT NULL, scopes TEXT NOT NULL, created_at TEXT NOT NULL,
    expires_at TEXT, revoked_at TEXT, grace_until TEXT);
CREATE TABLE IF NOT EXISTS outbox_events (
    event_id TEXT PRIMARY KEY, type TEXT NOT NULL, tenant TEXT NOT NULL,
    payload TEXT NOT NULL, occurred_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,
    published_at TEXT, dead_lettered_at TEXT);
CREATE TABLE IF NOT EXISTS fleets (
    fleet_id TEXT PRIMARY KEY, name TEXT NOT NULL, market TEXT NOT NULL,
    ce_business_id TEXT NOT NULL, created_at TEXT NOT NULL);
"""


def _dt(s: Optional[str]) -> Optional[datetime]:
    if s is None:
        return None
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _iso(d: Optional[datetime]) -> Optional[str]:
    return d.isoformat() if d is not None else None


class SqliteSeamStore(ApiKeyStore):
    """One SQLite file behind all five seam store contracts."""

    def __init__(self, path: str, clock=time.time):
        if not path:
            raise ValueError("sqlite path required — use the in-memory "
                             "stores if you want volatility to be explicit")
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()
        self._clock = clock  # wall clock for durability across restarts

    # -- quotes -----------------------------------------------------------
    def get_quote(self, quote_id: str) -> Optional[StoredQuote]:
        with self._lock:
            r = self._db.execute(
                "SELECT tenant, intake, amount_minor, currency, expires_at,"
                " engine FROM partner_quotes WHERE quote_id=?",
                (quote_id,)).fetchone()
        if r is None:
            return None
        return StoredQuote(quote_id=quote_id, tenant=r[0],
                           intake=json.loads(r[1]), amount_minor=r[2],
                           currency=r[3], expires_at=_dt(r[4]), engine=r[5])

    def put_quote(self, quote: StoredQuote) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO partner_quotes VALUES (?,?,?,?,?,?,?)",
                (quote.quote_id, quote.tenant,
                 json.dumps(quote.intake, default=str),
                 quote.amount_minor, quote.currency,
                 _iso(quote.expires_at), quote.engine))
            self._db.commit()

    # -- bookings ---------------------------------------------------------
    def get_booking(self, booking_id: str) -> Optional[StoredBooking]:
        with self._lock:
            r = self._db.execute(
                "SELECT tenant, quote_id, correlation_id, amount_minor,"
                " currency, status, created_at, driver_id, vehicle_plate,"
                " invoice_id FROM partner_bookings WHERE booking_id=?",
                (booking_id,)).fetchone()
        if r is None:
            return None
        return StoredBooking(booking_id=booking_id, tenant=r[0],
                             quote_id=r[1], correlation_id=r[2],
                             amount_minor=r[3], currency=r[4], status=r[5],
                             created_at=_dt(r[6]), driver_id=r[7],
                             vehicle_plate=r[8], invoice_id=r[9])

    def put_booking(self, booking: StoredBooking) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO partner_bookings VALUES"
                " (?,?,?,?,?,?,?,?,?,?,?)",
                (booking.booking_id, booking.tenant, booking.quote_id,
                 booking.correlation_id, booking.amount_minor,
                 booking.currency, booking.status,
                 _iso(booking.created_at), booking.driver_id,
                 booking.vehicle_plate, booking.invoice_id))
            self._db.commit()

    # -- idempotency (Redis SET-NX-PX contract, wall clock) ---------------
    def set_nx(self, key: str, value: tuple, ttl_s: int) -> bool:
        now = self._clock()
        with self._lock:
            self._db.execute("DELETE FROM idem_keys WHERE expires_at<=?",
                             (now,))
            cur = self._db.execute(
                "INSERT OR IGNORE INTO idem_keys VALUES (?,?,?,?)",
                (key, value[0], json.dumps(value[1]), now + ttl_s))
            self._db.commit()
            return cur.rowcount == 1

    def get_idem(self, key: str) -> Optional[tuple]:
        now = self._clock()
        with self._lock:
            self._db.execute("DELETE FROM idem_keys WHERE expires_at<=?",
                             (now,))
            r = self._db.execute(
                "SELECT state, result FROM idem_keys WHERE key=?",
                (key,)).fetchone()
            self._db.commit()
        if r is None:
            return None
        return (r[0], json.loads(r[1]) if r[1] is not None else None)

    def put_idem(self, key: str, value: tuple, ttl_s: int) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO idem_keys VALUES (?,?,?,?)",
                (key, value[0], json.dumps(value[1]),
                 self._clock() + ttl_s))
            self._db.commit()

    # -- fleets set up for Concierge businesses (bridge/fleets.py) --------
    def put_fleet(self, f) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO fleets VALUES (?,?,?,?,?)",
                (f.fleet_id, f.name, f.market, f.ce_business_id,
                 _iso(f.created_at)))
            self._db.commit()

    def _row_to_fleet(self, r):
        from .fleets import Fleet
        return Fleet(fleet_id=r[0], name=r[1], market=r[2],
                     ce_business_id=r[3], created_at=_dt(r[4]))

    def get_fleet(self, fleet_id: str):
        with self._lock:
            r = self._db.execute("SELECT * FROM fleets WHERE fleet_id=?",
                                 (fleet_id,)).fetchone()
        return self._row_to_fleet(r) if r else None

    def list_fleets(self) -> list:
        with self._lock:
            rows = self._db.execute("SELECT * FROM fleets").fetchall()
        return [self._row_to_fleet(r) for r in rows]

    # -- api keys (ApiKeyStore contract) -----------------------------------
    def put(self, key: ApiKey) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO api_keys VALUES (?,?,?,?,?,?,?,?,?)",
                (key.key_hash, key.key_id, key.tenant, key.label,
                 json.dumps(sorted(key.scopes)), _iso(key.created_at),
                 _iso(key.expires_at), _iso(key.revoked_at),
                 _iso(key.grace_until)))
            self._db.commit()

    def _row_to_key(self, r) -> ApiKey:
        return ApiKey(key_id=r[1], key_hash=r[0], tenant=r[2], label=r[3],
                      scopes=frozenset(json.loads(r[4])),
                      created_at=_dt(r[5]), expires_at=_dt(r[6]),
                      revoked_at=_dt(r[7]), grace_until=_dt(r[8]))

    def by_hash(self, key_hash: str) -> Optional[ApiKey]:
        with self._lock:
            r = self._db.execute("SELECT * FROM api_keys WHERE key_hash=?",
                                 (key_hash,)).fetchone()
        return self._row_to_key(r) if r else None

    def for_tenant(self, tenant: str) -> list:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM api_keys WHERE tenant=?", (tenant,)).fetchall()
        return [self._row_to_key(r) for r in rows]

    def revoke(self, key_id: str, now: datetime) -> ApiKey:
        with self._lock:
            r = self._db.execute("SELECT * FROM api_keys WHERE key_id=?",
                                 (key_id,)).fetchone()
            if r is None:
                raise ApiKeyError(f"unknown key_id {key_id!r}")
            k = self._row_to_key(r)
            if k.revoked_at is not None:
                raise ApiKeyError("already revoked")
            rec = ApiKey(key_id=k.key_id, key_hash=k.key_hash,
                         tenant=k.tenant, label=k.label, scopes=k.scopes,
                         created_at=k.created_at, expires_at=k.expires_at,
                         revoked_at=now, grace_until=k.grace_until)
            self._db.execute(
                "UPDATE api_keys SET revoked_at=? WHERE key_hash=?",
                (_iso(now), k.key_hash))
            self._db.commit()
            return rec

    # -- outbox -------------------------------------------------------------
    def put_event(self, row: OutboxRow) -> None:
        """Insert a new outbox row (full state — an operator may seed a
        dead-lettered row directly). INSERT OR IGNORE: the producer-side
        dedupe contract is that event_id is unique."""
        with self._lock:
            self._db.execute(
                "INSERT OR IGNORE INTO outbox_events VALUES"
                " (?,?,?,?,?,?,?,?,?)",
                (row.event_id, row.type, row.tenant,
                 json.dumps(row.payload), _iso(row.occurred_at),
                 row.attempts, row.last_error, _iso(row.published_at),
                 _iso(row.dead_lettered_at)))
            self._db.commit()

    def _row_to_event(self, r) -> OutboxRow:
        return OutboxRow(event_id=r[0], type=r[1], tenant=r[2],
                         payload=json.loads(r[3]), occurred_at=_dt(r[4]),
                         attempts=r[5], last_error=r[6],
                         published_at=_dt(r[7]), dead_lettered_at=_dt(r[8]))

    def pending_events(self) -> list:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM outbox_events WHERE published_at IS NULL"
                " AND dead_lettered_at IS NULL ORDER BY occurred_at"
                ).fetchall()
        return [self._row_to_event(r) for r in rows]

    def update_event(self, row: OutboxRow) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE outbox_events SET attempts=?, last_error=?,"
                " published_at=?, dead_lettered_at=? WHERE event_id=?",
                (row.attempts, row.last_error, _iso(row.published_at),
                 _iso(row.dead_lettered_at), row.event_id))
            self._db.commit()

    def dead_letters(self) -> list:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM outbox_events WHERE dead_lettered_at"
                " IS NOT NULL ORDER BY dead_lettered_at").fetchall()
        return [self._row_to_event(r) for r in rows]

    def requeue_event(self, event_id: str) -> bool:
        """Operator action: clear a dead letter for redelivery."""
        with self._lock:
            cur = self._db.execute(
                "UPDATE outbox_events SET attempts=0, last_error=NULL,"
                " dead_lettered_at=NULL WHERE event_id=?"
                " AND dead_lettered_at IS NOT NULL", (event_id,))
            self._db.commit()
            return cur.rowcount == 1

    def outbox_stats(self) -> dict:
        with self._lock:
            q = lambda sql_: self._db.execute(sql_).fetchone()[0]  # noqa: E731
            return {
                "pending": q("SELECT COUNT(*) FROM outbox_events WHERE"
                             " published_at IS NULL AND dead_lettered_at"
                             " IS NULL"),
                "delivered": q("SELECT COUNT(*) FROM outbox_events WHERE"
                               " published_at IS NOT NULL"),
                "dead_lettered": q("SELECT COUNT(*) FROM outbox_events"
                                   " WHERE dead_lettered_at IS NOT NULL"),
                "total": q("SELECT COUNT(*) FROM outbox_events"),
            }


# --- Protocol views -------------------------------------------------------
# PartnerFlow's QuoteStore/BookingStore/IdemStore Protocols all spell
# their verbs get/put — one object cannot satisfy all three without
# ambiguity. These thin views pin each Protocol to the seam store's
# explicit methods; serve_partner_api wires them.

class QuoteStoreView:
    def __init__(self, seam: SqliteSeamStore):
        self._s = seam

    def get(self, quote_id):
        return self._s.get_quote(quote_id)

    def put(self, quote):
        self._s.put_quote(quote)


class BookingStoreView:
    def __init__(self, seam: SqliteSeamStore):
        self._s = seam

    def get(self, booking_id):
        return self._s.get_booking(booking_id)

    def put(self, booking):
        self._s.put_booking(booking)


class IdemStoreView:
    """IdempotencyGuard's store contract (Redis SET-NX-PX semantics)."""

    def __init__(self, seam: SqliteSeamStore):
        self._s = seam

    def set_nx(self, key, value, ttl_s):
        return self._s.set_nx(key, value, ttl_s)

    def get(self, key):
        return self._s.get_idem(key)

    def put(self, key, value, ttl_s):
        self._s.put_idem(key, value, ttl_s)
