"""Farm-in bookings -> ERPNext (the standalone partner edge's second half).

The partner edge (scripts/serve_partner_api.py) books Concierge demand in
its own seam store. Ops work in the ERPNext desk, so every booking.created
is also pushed to the bench over Frappe REST:

    POST {bench}/api/method/livery_core.api.partner_sync_api.farm_in
    Authorization: token <api_key>:<api_secret>

which creates the draft Sales Order + Livery Ride (idempotent on
booking_id, so a retry or a replay never duplicates). Delivery runs on a
background thread with backoff — a slow or down bench never blocks a
booking; the attempt is logged and retried, and after `max_attempts` it is
logged as needing a replay (the bench call is safe to repeat by hand).
"""

from __future__ import annotations

import json
import queue
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Callable, Optional

FARM_IN_METHOD = "livery_core.api.partner_sync_api.farm_in"


def iso_pickup(value) -> str:
    """datetime or ISO-8601 -> ISO-8601 with its UTC offset ("" stays "").
    The bench converts to the site's own timezone (partner_sync_api), so a
    Lagos site shows the pickup in Lagos time, not UTC."""
    if not value:
        return ""
    dt = (value if isinstance(value, datetime)
          else datetime.fromisoformat(str(value).replace("Z", "+00:00")))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def farm_in_form(tenant: str, payload: dict) -> dict:
    """The farm_in call's form fields for one booking.created payload."""
    return {
        "booking_id": payload["booking_id"],
        "tenant": tenant,
        "quote_id": payload.get("quote_id", ""),
        "amount_minor": str(int(payload["amount_minor"])),
        "currency": payload["currency"],
        "correlation_id": payload.get("correlation_id", ""),
        "pickup_at": iso_pickup(payload.get("pickup_at", "")),
        "pickup_address": payload.get("pickup_address", ""),
        "dropoff_address": payload.get("dropoff_address", ""),
    }


def bench_poster(bench_url: str, api_key: str, api_secret: str, *,
                 host_header: str = "", timeout: float = 20.0
                 ) -> Callable[[dict], dict]:
    """POST farm_in form fields to the bench; returns the method's message.
    host_header names the Frappe site when the URL is a cluster service."""
    url = bench_url.rstrip("/") + "/api/method/" + FARM_IN_METHOD

    def post(form: dict) -> dict:
        req = urllib.request.Request(
            url, data=urllib.parse.urlencode(form).encode(), method="POST",
            headers={"Authorization": f"token {api_key}:{api_secret}",
                     "Accept": "application/json",
                     **({"Host": host_header} if host_header else {})})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}").get("message") or {}
    return post


class ErpSync:
    """Background, retrying hand-off of booking.created rows to the bench."""

    def __init__(self, post: Callable[[dict], dict], *, max_attempts: int = 8,
                 base_delay: float = 2.0, log=print,
                 sleep: Callable[[float], None] = time.sleep,
                 enrich: Optional[Callable[[dict], dict]] = None):
        """enrich(payload) adds what booking.created does not carry
        (pickup time and addresses, correlation_id) from the edge's own quote/booking
        stores — the CE event contract itself stays unchanged."""
        self._post, self._max, self._base = post, max_attempts, base_delay
        self._enrich = enrich or (lambda p: p)
        self._log, self._sleep = log, sleep
        self._q: "queue.Queue[tuple[str, dict]]" = queue.Queue()

    def offer(self, row) -> None:
        """Outbox-sink hook: queue farm-in for booking.created rows only."""
        if row.type == "booking.created" and (row.payload or {}).get("booking_id"):
            self._q.put((row.tenant, dict(row.payload)))

    def deliver_one(self, tenant: str, payload: dict) -> Optional[dict]:
        """Try until the bench accepts or attempts run out (None)."""
        try:
            payload = {**payload, **(self._enrich(dict(payload)) or {})}
        except Exception as exc:  # noqa: BLE001 — book without the extras
            self._log(f"[erp] enrich failed for {payload.get('booking_id')}: "
                      f"{exc}", flush=True)
        form = farm_in_form(tenant, payload)
        for attempt in range(1, self._max + 1):
            try:
                out = self._post(form)
                self._log(f"[erp] {form['booking_id']} -> sales order "
                          f"{out.get('sales_order')} ride {out.get('ride')}"
                          f"{'' if out.get('created', True) else ' (already there)'}",
                          flush=True)
                return out
            except Exception as exc:  # noqa: BLE001 — logged + retried
                self._log(f"[erp] {form['booking_id']} attempt {attempt}/"
                          f"{self._max} failed: {exc}", flush=True)
                if attempt < self._max:
                    self._sleep(min(self._base * 2 ** (attempt - 1), 120))
        self._log(f"[erp] {form['booking_id']} NOT in ERPNext after "
                  f"{self._max} attempts — replay farm_in for it", flush=True)
        return None

    def run_forever(self) -> None:
        while True:
            tenant, payload = self._q.get()
            self.deliver_one(tenant, payload)

    def start(self) -> "ErpSync":
        threading.Thread(target=self.run_forever, daemon=True,
                         name="erp-sync").start()
        return self
