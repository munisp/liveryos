"""Which outbox events Concierge Engine takes (the rest are Skipped)."""

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.adapters.outbox import OutboxRow, ce_skip_reason  # noqa: E402

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def row(type_, payload):
    return OutboxRow("e1", type_, "lagos_vip", payload, NOW)


def test_booking_topics_sent_only_with_booking_id():
    for t in ("booking.created", "trip.assigned", "trip.status_changed",
              "invoice.paid", "incident.reported"):
        assert ce_skip_reason(row(t, {"booking_id": "bk_1"})) is None
        assert "no booking_id" in ce_skip_reason(row(t, {"ride": "R-1"}))


def test_open_topics_always_sent():
    assert ce_skip_reason(row("partnerlead.submitted", {})) is None
    assert ce_skip_reason(row("affiliate.statement_ready", {})) is None


def test_unknown_topics_skipped():
    reason = ce_skip_reason(row("invoice.issued", {"booking_id": "bk_1"}))
    assert reason and "invoice.issued" in reason


def test_empty_payload_is_safe():
    assert ce_skip_reason(row("trip.assigned", None)) is not None


# --- wire format the CE webhook accepts --------------------------------------

def test_doc_to_row_tags_naive_db_datetimes_as_utc():
    from types import SimpleNamespace
    from livery_core.adapters.frappe_outbox import _doc_to_row
    doc = SimpleNamespace(event_id="e", type="trip.assigned", tenant="t",
                          payload='{"booking_id": "b"}', attempts=0,
                          occurred_at=datetime(2026, 12, 13, 15, 49, 20),  # as the bench returns it
                          published_at=None, dead_lettered_at=None, last_error=None)
    row = _doc_to_row(doc)
    assert row.occurred_at.tzinfo is not None
    assert row.occurred_at.isoformat() == "2026-12-13T15:49:20+00:00"


def test_default_transport_turns_http_errors_into_delivery_errors():
    import http.server
    import threading
    from livery_core.adapters.outbox import DeliveryError, webhook_deliver

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(400); self.end_headers()
            self.wfile.write(b'{"error":"rejected"}')

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    deliver = webhook_deliver(f"http://127.0.0.1:{srv.server_port}/", "s")
    try:
        deliver(row("trip.assigned", {"booking_id": "b"}))
        assert False, "400 must raise DeliveryError"
    except DeliveryError as e:
        assert "400" in str(e) and "rejected" in str(e)
    finally:
        srv.server_close()
    dead = webhook_deliver("http://127.0.0.1:9/", "s")   # nothing listens
    try:
        dead(row("trip.assigned", {"booking_id": "b"}))
        assert False
    except DeliveryError as e:
        assert "unreachable" in str(e)


def test_lost_found_site_time_becomes_utc_for_the_event():
    from types import SimpleNamespace
    from livery_core.api.lost_found_api import _doc_to_case
    doc = SimpleNamespace(case_id="c", tenant="t", ride="r", reporter="passenger",
                          status="LOST", description="bag", contact="", matched_case="",
                          reported_at=datetime(2026, 12, 13, 17, 8, 26))   # Lagos desk time
    assert _doc_to_case(doc, "Africa/Lagos").reported_at.isoformat() == "2026-12-13T16:08:26+00:00"
    assert _doc_to_case(doc).reported_at.isoformat() == "2026-12-13T17:08:26+00:00"
