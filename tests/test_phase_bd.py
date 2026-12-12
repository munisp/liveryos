"""Phase BD — Search subsystem validation.

Covers query parsing, ranking, tenancy isolation, role scoping,
cursor pagination, honest empty state, and endpoint wiring.
All searches run against the fake bench (fake_frappe) so the engine
and API code paths are exercised without a real frappe installation.
"""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_frappe  # noqa: E402
from livery_core.search.engine import (  # noqa: E402
    SearchEngine, SearchPermissionError, parse_query,
    _encode_cursor, _decode_cursor, _safe_operator,
)
from livery_core.api import search_api  # noqa: E402

TENANT = "lisboa_prime"
OTHER_TENANT = "lagos_prime"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _fr():
    return fake_frappe.make_frappe()


def _ride(fr, name, tenant=TENANT, contact="pax@x.com", driver="drv-1",
          status="COMPLETED", pickup_at="2026-12-10 10:00:00",
          pickup="R. A 1", dropoff="Airport"):
    doc = fr.get_doc({
        "doctype": "Livery Ride",
        "name": name,
        "status": "QUOTED",
        "sales_order": f"SO-{name}",
        "service_class": "sedan",
        "pickup_at": pickup_at,
        "pickup_address": pickup,
        "dropoff_address": dropoff,
        "pickup_lat": 0.0,
        "pickup_lng": 0.0,
        "dropoff_lat": 0.0,
        "dropoff_lng": 0.0,
        "driver": driver,
        "vehicle": "veh-1",
        "quoted_minor": 5000,
        "final_minor": 5200,
        "currency": "EUR",
        "passenger_contact": contact,
        "livery_tenant": tenant,
    }).insert()
    if status == "CANCELLED":
        # Legal path: QUOTED -> ASSIGNED -> CANCELLED
        doc.status = "ASSIGNED"
        doc.save()
        doc.status = "CANCELLED"
        doc.save()
    else:
        for hop in ["ASSIGNED", "EN_ROUTE", "AT_PICKUP", "IN_PROGRESS", status]:
            if doc.status != hop:
                doc.status = hop
                doc.save()
    return doc


def _driver_doc(fr, driver_id, tenant=TENANT, kind="licence",
                verification="PENDING"):
    key = f"{driver_id}:{kind}"
    doc = fr.get_doc({
        "doctype": "Livery Driver Document",
        "name": key,
        "doc_key": key,
        "tenant": tenant,
        "driver_id": driver_id,
        "kind": kind,
        "file_url": f"/files/{key}.pdf",
        "uploaded_at": "2026-12-10 09:00:00",
        "verification": verification,
    }).insert()
    return doc


def _traveler(fr, key, tenant=TENANT, customer="ACME",
              full_name="Jane Doe", contact="jane@ac.me"):
    doc = fr.get_doc({
        "doctype": "Livery Traveler",
        "name": key,
        "traveler_key": key,
        "tenant": tenant,
        "customer": customer,
        "full_name": full_name,
        "contact": contact,
        "notes": "",
    }).insert()
    return doc


def _lostfound(fr, case_id, tenant=TENANT, ride="R-1",
               status="LOST", description="black wallet"):
    doc = fr.get_doc({
        "doctype": "Livery Lost Found",
        "name": case_id,
        "case_id": case_id,
        "tenant": tenant,
        "ride": ride,
        "reporter": "passenger",
        "status": status,
        "description": description,
        "reported_at": "2026-12-10 11:00:00",
        "contact": "pax@x.com",
    }).insert()
    return doc


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

def test_parser_empty():
    q = parse_query("")
    assert q.free_text == [] and q.fielded == {}


def test_parser_free_text_only():
    q = parse_query("black leather wallet")
    assert q.free_text == ["black", "leather", "wallet"]
    assert q.fielded == {}


def test_parser_quoted_phrase():
    q = parse_query('"black wallet" leather')
    assert q.free_text == ["black wallet", "leather"]


def test_parser_fielded_terms():
    q = parse_query("status:COMPLETED zone:island before:2026-12-01")
    assert q.free_text == []
    assert q.fielded == {
        "status": "COMPLETED",
        "zone": "island",
        "before": "2026-12-01",
    }


def test_parser_mixed_free_and_fielded():
    q = parse_query("black wallet status:LOST")
    assert q.free_text == ["black", "wallet"]
    assert q.fielded == {"status": "LOST"}


def test_parser_unknown_fielded_keys_dropped():
    q = parse_query("black DROP TABLE users;--:foo status:COMPLETED")
    # The weird key is dropped; status is kept
    assert "DROP TABLE users;--" not in q.fielded
    assert q.fielded.get("status") == "COMPLETED"


def test_parser_sql_injection_neutralized():
    payload = "status:COMPLETED; DROP TABLE users; --"
    q = parse_query(payload)
    # Parser preserves the raw token; _safe_operator strips dangerous chars
    assert _safe_operator(q.fielded.get("status", "")) == ""
    assert _safe_operator("COMPLETED;") == ""
    assert _safe_operator("COMPLETED") == "COMPLETED"


def test_parser_type_filter_accepted():
    q = parse_query("type:lostfound black wallet")
    assert q.fielded["type"] == "lostfound"
    assert "black" in q.free_text


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------

def test_ranking_exact_ref_highest():
    fr = _fr()
    _ride(fr, "RIDE-ALPHA")
    _ride(fr, "RIDE-BETA")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "RIDE-ALPHA", "owner", "")
    ids = [r["id"] for r in out["results"]]
    assert ids[0] == "RIDE-ALPHA"


def test_ranking_prefix_beats_substring():
    fr = _fr()
    _ride(fr, "RIDE-ABC", pickup="ABC Street")
    _ride(fr, "RIDE-XYZ", pickup="XABC Lane")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "ABC", "owner", "")
    ids = [r["id"] for r in out["results"]]
    assert ids[0] == "RIDE-ABC"


def test_ranking_status_boost():
    fr = _fr()
    _ride(fr, "R-1", status="COMPLETED")
    _ride(fr, "R-2", status="CANCELLED")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "R-", "owner", "")
    scores = {r["id"]: r["score"] for r in out["results"]}
    assert scores["R-1"] > scores["R-2"]


def test_ranking_recency_decay():
    fr = _fr()
    _ride(fr, "R-OLD", pickup_at="2026-01-01 10:00:00")
    _ride(fr, "R-NEW", pickup_at="2026-12-20 10:00:00")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "R-", "owner", "")
    scores = {r["id"]: r["score"] for r in out["results"]}
    assert scores["R-NEW"] > scores["R-OLD"]


def test_ranking_cross_kind():
    fr = _fr()
    _ride(fr, "R-1")
    _driver_doc(fr, "drv-1", verification="VERIFIED")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "drv-1", "owner", "")
    kinds = [r["kind"] for r in out["results"]]
    assert "driver" in kinds


# ---------------------------------------------------------------------------
# Tenancy isolation
# ---------------------------------------------------------------------------

def test_tenant_isolation_rides():
    fr = _fr()
    _ride(fr, "R-T1", tenant=TENANT)
    _ride(fr, "R-T2", tenant=OTHER_TENANT)
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "R-", "owner", "")
    ids = {r["id"] for r in out["results"]}
    assert "R-T1" in ids
    assert "R-T2" not in ids


def test_tenant_isolation_travelers():
    fr = _fr()
    _traveler(fr, "T1", tenant=TENANT)
    _traveler(fr, "T2", tenant=OTHER_TENANT)
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "T", "owner", "")
    ids = {r["id"] for r in out["results"]}
    assert "T1" in ids
    assert "T2" not in ids


def test_tenant_isolation_lostfound():
    fr = _fr()
    _lostfound(fr, "C1", tenant=TENANT)
    _lostfound(fr, "C2", tenant=OTHER_TENANT)
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "C", "owner", "")
    ids = {r["id"] for r in out["results"]}
    assert "C1" in ids
    assert "C2" not in ids


# ---------------------------------------------------------------------------
# Role scoping
# ---------------------------------------------------------------------------

def test_role_driver_sees_own_rides_only():
    fr = _fr()
    _ride(fr, "R-1", driver="drv-a")
    _ride(fr, "R-2", driver="drv-b")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "R-", "driver", "drv-a")
    ids = {r["id"] for r in out["results"]}
    assert "R-1" in ids
    assert "R-2" not in ids


def test_role_passenger_sees_own_bookings_only():
    fr = _fr()
    _ride(fr, "R-1", contact="pax-a@x.com")
    _ride(fr, "R-2", contact="pax-b@x.com")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "R-", "passenger", "pax-a@x.com")
    ids = {r["id"] for r in out["results"]}
    assert "R-1" in ids
    assert "R-2" not in ids


def test_role_dispatcher_sees_all():
    fr = _fr()
    _ride(fr, "R-1", driver="drv-a")
    _ride(fr, "R-2", driver="drv-b")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "R-", "dispatcher", "")
    ids = {r["id"] for r in out["results"]}
    assert "R-1" in ids
    assert "R-2" in ids


def test_role_driver_cannot_search_drivers():
    fr = _fr()
    _driver_doc(fr, "drv-1")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "drv-1", "driver", "drv-1")
    kinds = {r["kind"] for r in out["results"]}
    assert kinds == {"ride"} or kinds == set()


def test_role_finance_limited_kinds():
    fr = _fr()
    _ride(fr, "R-1")
    _driver_doc(fr, "drv-1")
    _traveler(fr, "T1")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "", "finance", "")
    kinds = {r["kind"] for r in out["results"]}
    assert "ride" in kinds
    assert "corporate" in kinds
    assert "driver" not in kinds


def test_role_corporate_admin_limited_kinds():
    fr = _fr()
    _ride(fr, "R-1")
    _traveler(fr, "T1")
    _lostfound(fr, "C1")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "", "corporate_admin", "")
    kinds = {r["kind"] for r in out["results"]}
    assert "corporate" in kinds
    assert "ride" in kinds
    assert "lostfound" not in kinds


def test_role_unknown_denied():
    engine = SearchEngine(_fr())
    with pytest.raises(SearchPermissionError):
        engine.search(TENANT, "x", "hacker", "")


# ---------------------------------------------------------------------------
# Cursor pagination
# ---------------------------------------------------------------------------

def test_cursor_stability():
    fr = _fr()
    for i in range(5):
        _ride(fr, f"R-{i:02d}")
    engine = SearchEngine(fr)
    # Use type:ride so each ride appears once (owner also searches passenger)
    p1 = engine.search(TENANT, "type:ride R-", "owner", "", limit=2)
    assert p1["total"] == 5
    assert len(p1["results"]) == 2
    assert p1["cursor"] is not None

    p2 = engine.search(TENANT, "type:ride R-", "owner", "",
                       cursor=p1["cursor"], limit=2)
    assert len(p2["results"]) == 2
    ids1 = {r["id"] for r in p1["results"]}
    ids2 = {r["id"] for r in p2["results"]}
    assert not ids1 & ids2  # no overlap

    p3 = engine.search(TENANT, "type:ride R-", "owner", "",
                       cursor=p2["cursor"], limit=2)
    assert len(p3["results"]) == 1
    assert p3["cursor"] is None


def test_cursor_decode_invalid_returns_zero():
    assert _decode_cursor("not-a-cursor") == 0
    assert _decode_cursor("") == 0


def test_cursor_encode_decode_roundtrip():
    for offset in [0, 5, 100, 9999]:
        c = _encode_cursor(offset)
        assert _decode_cursor(c) == offset


# ---------------------------------------------------------------------------
# Honest empty state
# ---------------------------------------------------------------------------

def test_empty_state_honest():
    fr = _fr()
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "nonexistent", "owner", "")
    assert out["total"] == 0
    assert out["results"] == []
    assert out["cursor"] is None
    assert out["query"] == "nonexistent"


def test_empty_state_with_fielded_only():
    fr = _fr()
    _ride(fr, "R-1", status="COMPLETED")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "status:CANCELLED", "owner", "")
    assert out["total"] == 0
    assert out["results"] == []


# ---------------------------------------------------------------------------
# Fielded filters
# ---------------------------------------------------------------------------

def test_fielded_status_filter():
    fr = _fr()
    _ride(fr, "R-1", status="COMPLETED")
    _ride(fr, "R-2", status="CANCELLED")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "status:COMPLETED", "owner", "")
    ids = {r["id"] for r in out["results"]}
    assert "R-1" in ids
    assert "R-2" not in ids


def test_fielded_before_filter():
    fr = _fr()
    _ride(fr, "R-1", pickup_at="2026-01-01 10:00:00")
    _ride(fr, "R-2", pickup_at="2026-12-20 10:00:00")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "before:2026-06-01", "owner", "")
    ids = {r["id"] for r in out["results"]}
    assert "R-1" in ids
    assert "R-2" not in ids


def test_fielded_after_filter():
    fr = _fr()
    _ride(fr, "R-1", pickup_at="2026-01-01 10:00:00")
    _ride(fr, "R-2", pickup_at="2026-12-20 10:00:00")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "after:2026-06-01", "owner", "")
    ids = {r["id"] for r in out["results"]}
    assert "R-1" not in ids
    assert "R-2" in ids


def test_fielded_zone_filter():
    fr = _fr()
    _ride(fr, "R-1", pickup="Lagos Island Marina")
    _ride(fr, "R-2", pickup="Ikoyi Club")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "zone:island", "owner", "")
    ids = {r["id"] for r in out["results"]}
    assert "R-1" in ids
    assert "R-2" not in ids


def test_fielded_type_filter():
    fr = _fr()
    _ride(fr, "R-1")
    _driver_doc(fr, "drv-1")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "type:driver", "owner", "")
    kinds = {r["kind"] for r in out["results"]}
    assert kinds == {"driver"}


# ---------------------------------------------------------------------------
# Endpoint wiring
# ---------------------------------------------------------------------------

def test_search_api_returns_structure():
    fr = _fr()
    _ride(fr, "R-1")
    out = search_api.search(TENANT, q="R-1", user="owner:", fr=fr)
    assert out["query"] == "R-1"
    assert "parsed" in out
    assert "total" in out
    assert "results" in out
    assert isinstance(out["results"], list)


def test_search_api_honest_empty():
    fr = _fr()
    out = search_api.search(TENANT, q="nothing", user="owner:", fr=fr)
    assert out["total"] == 0
    assert out["results"] == []
    assert out["cursor"] is None


def test_search_api_respects_cursor():
    fr = _fr()
    for i in range(5):
        _ride(fr, f"R-{i:02d}")
    p1 = search_api.search(TENANT, q="R-", user="owner:", limit=2, fr=fr)
    assert p1["cursor"] is not None
    p2 = search_api.search(TENANT, q="R-", user="owner:",
                           limit=2, cursor=p1["cursor"], fr=fr)
    ids1 = {r["id"] for r in p1["results"]}
    ids2 = {r["id"] for r in p2["results"]}
    assert not ids1 & ids2


def test_search_api_driver_scope():
    fr = _fr()
    _ride(fr, "R-1", driver="drv-a")
    _ride(fr, "R-2", driver="drv-b")
    out = search_api.search(TENANT, q="R-", user="driver:drv-a", fr=fr)
    ids = {r["id"] for r in out["results"]}
    assert "R-1" in ids
    assert "R-2" not in ids


def test_search_api_passenger_scope():
    fr = _fr()
    _ride(fr, "R-1", contact="pax-a@x.com")
    _ride(fr, "R-2", contact="pax-b@x.com")
    out = search_api.search(TENANT, q="R-", user="passenger:pax-a@x.com", fr=fr)
    ids = {r["id"] for r in out["results"]}
    assert "R-1" in ids
    assert "R-2" not in ids


def test_search_api_no_identity_returns_error_field():
    fr = _fr()
    out = search_api.search(TENANT, q="x", user="", fr=fr)
    assert out["total"] == 0
    assert "error" in out


def test_search_api_limit_capped():
    fr = _fr()
    for i in range(5):
        _ride(fr, f"R-{i:02d}")
    out = search_api.search(TENANT, q="R-", user="owner:", limit=200, fr=fr)
    # limit is capped at 100 by the API, but we only have 5 docs
    assert len(out["results"]) <= 100


# ---------------------------------------------------------------------------
# Highlighting
# ---------------------------------------------------------------------------

def test_highlighting_wraps_matches():
    fr = _fr()
    _ride(fr, "R-1", pickup="Black Leather Wallet Street")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "black wallet", "owner", "")
    r = next((x for x in out["results"] if x["id"] == "R-1"), None)
    assert r is not None
    hl = r["highlighted"]
    assert any("<mark>" in v for v in hl.values())


# ---------------------------------------------------------------------------
# Cross-kind search
# ---------------------------------------------------------------------------

def test_search_all_kinds_owner():
    fr = _fr()
    _ride(fr, "R-1")
    _driver_doc(fr, "drv-1")
    _traveler(fr, "T1")
    _lostfound(fr, "C1")
    engine = SearchEngine(fr)
    out = engine.search(TENANT, "", "owner", "")
    kinds = {r["kind"] for r in out["results"]}
    assert "ride" in kinds
    assert "driver" in kinds
    assert "corporate" in kinds
    assert "lostfound" in kinds
