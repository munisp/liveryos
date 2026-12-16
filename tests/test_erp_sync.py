"""Partner edge -> ERPNext farm-in hand-off (bridge/erp_sync.py)."""

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.adapters.outbox import OutboxRow  # noqa: E402
from livery_core.bridge.erp_sync import (ErpSync, farm_in_form,  # noqa: E402
                                         iso_pickup)

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
PAYLOAD = {"booking_id": "bk_1", "quote_id": "q_1", "amount_minor": 4500000,
           "currency": "NGN", "correlation_id": "c_1",
           "pickup_at": "2026-12-14T09:30:00+01:00"}
quiet = lambda *a, **k: None  # noqa: E731


def test_pickup_sent_as_utc_iso():
    assert iso_pickup("2026-12-14T09:30:00+01:00") == "2026-12-14T08:30:00+00:00"
    assert iso_pickup("2026-12-14T08:30:00Z") == "2026-12-14T08:30:00+00:00"
    assert iso_pickup("") == ""


def test_bench_shows_pickup_in_site_time():
    from livery_core.api.partner_sync import to_site_local
    assert to_site_local("2026-12-14T08:30:00+00:00", "Africa/Lagos") == "2026-12-14 09:30:00"
    assert to_site_local("2026-12-14T08:30:00+00:00", "Europe/Lisbon") == "2026-12-14 08:30:00"
    assert to_site_local("2026-12-14 09:30:00", "Africa/Lagos") == "2026-12-14 09:30:00"
    assert to_site_local("", "Africa/Lagos") == ""


def test_form_fields():
    f = farm_in_form("lagos_vip", PAYLOAD)
    assert f == {"booking_id": "bk_1", "tenant": "lagos_vip", "quote_id": "q_1",
                 "amount_minor": "4500000", "currency": "NGN",
                 "correlation_id": "c_1", "pickup_at": "2026-12-14T08:30:00+00:00",
                 "pickup_address": "", "dropoff_address": ""}


def test_only_booking_created_is_queued():
    sync = ErpSync(lambda f: {}, log=quiet)
    sync.offer(OutboxRow("e1", "trip.assigned", "t", {"booking_id": "b"}, NOW))
    sync.offer(OutboxRow("e2", "booking.created", "t", {}, NOW))
    sync.offer(OutboxRow("e3", "booking.created", "t", dict(PAYLOAD), NOW))
    assert sync._q.qsize() == 1


def test_enrich_fills_pickup_from_the_edge_stores():
    sent = []
    sync = ErpSync(lambda f: sent.append(f) or {}, log=quiet,
                   enrich=lambda p: {"pickup_at": datetime(
                       2026, 12, 14, 8, 30, tzinfo=timezone.utc),
                       "pickup_address": "Aeroporto de Lisboa",
                       "dropoff_address": "Avenida da Liberdade 185",
                       "correlation_id": "c_9"})
    bare = {k: PAYLOAD[k] for k in ("booking_id", "quote_id",
                                     "amount_minor", "currency")}
    sync.deliver_one("lagos_vip", bare)
    assert sent[0]["pickup_at"] == "2026-12-14T08:30:00+00:00"
    assert sent[0]["correlation_id"] == "c_9"
    assert sent[0]["pickup_address"] == "Aeroporto de Lisboa"
    assert sent[0]["dropoff_address"] == "Avenida da Liberdade 185"


def test_retries_then_succeeds():
    calls = []

    def post(form):
        calls.append(form)
        if len(calls) < 3:
            raise OSError("bench down")
        return {"sales_order": "SO-1", "ride": "R-1", "created": True}
    sync = ErpSync(post, log=quiet, sleep=lambda s: None)
    assert sync.deliver_one("lagos_vip", PAYLOAD)["sales_order"] == "SO-1"
    assert len(calls) == 3


def test_gives_up_after_max_attempts():
    logs = []
    sync = ErpSync(lambda f: (_ for _ in ()).throw(OSError("x")),
                   max_attempts=2, log=lambda m, **k: logs.append(m),
                   sleep=lambda s: None)
    assert sync.deliver_one("t", PAYLOAD) is None
    assert "NOT in ERPNext" in logs[-1]
