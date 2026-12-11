import hashlib
import hmac
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "apps" / "livery_core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_frappe  # noqa: E402
from livery_core.adapters.position_ingest import PositionFix, PositionStore  # noqa: E402
from livery_core.adapters.telephony.whatsapp import (  # noqa: E402
    WhatsAppClient, WhatsAppNotConfigured, WhatsAppSignatureError,
    parse_inbound, verify_webhook_signature)
from livery_core.api import (  # noqa: E402
    document_api, geo_api, passenger_api)
from livery_core.geo import (  # noqa: E402
    Zone, point_in_polygon, zone_for)
from livery_core.geo.tracks import drivers_geojson, fixes_to_track_geojson  # noqa: E402

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)


# --- WhatsApp ---------------------------------------------------------------

def test_whatsapp_unconfigured_refuses_loudly():
    c = WhatsAppClient(phone_number_id=None, access_token=None)
    with pytest.raises(WhatsAppNotConfigured):
        c.send_text("+2348012345678", "hi")


def test_whatsapp_send_template_uses_governed_template():
    calls = []

    def fake_transport(url, headers, body):
        calls.append((url, headers, body))
        return {"messages": [{"id": "wamid.abc123"}]}

    c = WhatsAppClient(phone_number_id="123", access_token="tok",
                       transport=fake_transport)
    res = c.send_template("+351912345678", "tmpl_trip_assigned",
                          "Your driver Adel is on the way. Ref SO-1.")
    assert res.message_id == "wamid.abc123" and res.status == "accepted"
    url, headers, body = calls[0]
    assert url == "https://graph.facebook.com/v21.0/123/messages"
    assert headers["Authorization"] == "Bearer tok"
    assert body["template"]["name"] == "tmpl_trip_assigned"
    # body copy rides as a template PARAMETER — no free-form initiation
    assert body["template"]["components"][0]["parameters"][0]["text"] \
        .startswith("Your driver")


def test_whatsapp_signature_verified_before_parsing():
    secret = "appsecret"
    body = json.dumps({"entry": []}).encode()
    sig = "sha256=" + hmac.new(secret.encode(), body,
                               hashlib.sha256).hexdigest()
    verify_webhook_signature(body, sig, secret)          # must not raise
    with pytest.raises(WhatsAppSignatureError):
        verify_webhook_signature(body, "sha256=deadbeef", secret)
    with pytest.raises(WhatsAppSignatureError):
        verify_webhook_signature(body, "md5=whatever", secret)


def test_whatsapp_inbound_splits_statuses_and_messages():
    payload = {"entry": [{"changes": [{"value": {
        "statuses": [{"id": "wamid.1", "status": "delivered"},
                     {"id": "wamid.2", "status": "failed",
                      "errors": [{"code": 131047}]}],
        "messages": [
            {"from": "+234801", "id": "wamid.3", "timestamp": "1734000000",
             "type": "text", "text": {"body": "please add water"}},
            {"from": "+234802", "id": "wamid.4", "timestamp": "1734000001",
             "type": "image"},
        ]}}]}]}
    statuses, messages = parse_inbound(payload)
    assert [(s.message_id, s.status) for s in statuses] == [
        ("wamid.1", "delivered"), ("wamid.2", "failed")]
    assert statuses[1].error and "131047" in statuses[1].error
    assert len(messages) == 1 and messages[0].text == "please add water"


# --- geo zones ---------------------------------------------------------------

LIS_AIRPORT = Zone("LIS", ((38.76, -9.14), (38.79, -9.14),
                           (38.79, -9.11), (38.76, -9.11)), kind="airport")
LAGOS_ISLAND = Zone("lagos-island", ((6.44, 3.38), (6.46, 3.38),
                                     (6.46, 3.43), (6.44, 3.43)),
                    kind="island")


def test_point_in_polygon_inside_outside_boundary():
    poly = [(0.0, 0.0), (0.0, 2.0), (2.0, 2.0), (2.0, 0.0)]
    assert point_in_polygon(1.0, 1.0, poly)
    assert not point_in_polygon(3.0, 1.0, poly)
    assert point_in_polygon(0.0, 1.0, poly)      # boundary counts inside


def test_zone_for_most_specific_wins_deterministically():
    z = zone_for(38.775, -9.125, [LAGOS_ISLAND, LIS_AIRPORT])
    assert z is LIS_AIRPORT
    assert zone_for(6.45, 3.40, [LAGOS_ISLAND, LIS_AIRPORT]) is LAGOS_ISLAND
    assert zone_for(40.0, -9.0, [LAGOS_ISLAND, LIS_AIRPORT]) is None
    # airports outrank islands regardless of input order
    overlap_airport = Zone("Z-air", ((0, 0), (0, 4), (4, 4), (4, 0)),
                           kind="airport")
    overlap_island = Zone("A-isl", ((0, 0), (0, 4), (4, 4), (4, 0)),
                          kind="island")
    assert zone_for(2.0, 2.0, [overlap_island, overlap_airport]) \
        is overlap_airport


# --- geojson ----------------------------------------------------------------

def _fix(driver, lat, lng, at, speed=30.0):
    return PositionFix(device_id=f"veh-{driver}", driver_id=driver,
                       lat=lat, lng=lng, recorded_at=at, speed_kmh=speed)


def test_drivers_geojson_labels_stale_never_fakes_live():
    fresh = _fix("d1", 38.72, -9.14, NOW - timedelta(seconds=30))
    stale = _fix("d2", 38.73, -9.15, NOW - timedelta(minutes=10))
    fc = drivers_geojson([fresh, stale], now=NOW)
    by_driver = {f["properties"]["driver_id"]: f["properties"]
                 for f in fc["features"]}
    assert by_driver["d1"]["stale"] is False
    assert by_driver["d2"]["stale"] is True
    assert fc["features"][0]["geometry"]["coordinates"][0] == -9.14  # lng first


def test_track_geojson_orders_and_empty_is_honest():
    f1 = _fix("d1", 38.72, -9.14, NOW - timedelta(minutes=5))
    f2 = _fix("d1", 38.73, -9.13, NOW)
    feat = fixes_to_track_geojson([f2, f1], ride_id="R-1")   # out of order in
    assert feat["geometry"]["coordinates"][0] == [-9.14, 38.72]
    assert feat["properties"]["points"] == 2
    empty = fixes_to_track_geojson([], ride_id="R-2")
    assert empty["geometry"]["coordinates"] == []
    assert empty["properties"]["points"] == 0


def test_geo_api_honest_when_unwired_and_serves_from_store():
    fr = fake_frappe.make_frappe()
    out = geo_api.dispatch_map(fr=fr, store=None)
    assert out["features"] == [] and out["positions_wired"] is False
    store = PositionStore()
    store.put(_fix("d1", 38.72, -9.14, NOW))
    out2 = geo_api.dispatch_map(fr=fr, store=store, now=NOW)
    assert out2["positions_wired"] is True
    assert len(out2["features"]) == 1
    track = geo_api.ride_track("R-1", fr=fr, store=store, device_id="veh-d1")
    assert track["properties"]["points"] == 1


# --- driver documents ---------------------------------------------------------

def test_driver_doc_lifecycle_and_verified_protection():
    fr = fake_frappe.make_frappe()
    r = document_api.upload_driver_doc(
        "lisboa_prime", "drv-1", "licence", "/files/lic.pdf",
        "2027-05-01", fr=fr)
    assert r["created"] and r["verification"] == "PENDING"
    docs = document_api.my_documents("drv-1", fr=fr)
    assert docs[0]["verification"] == "PENDING"
    document_api.review_document("drv-1:licence", "VERIFIED", fr=fr)
    # verified doc cannot be silently overwritten by a new upload
    r2 = document_api.upload_driver_doc(
        "lisboa_prime", "drv-1", "licence", "/files/new.pdf",
        "2028-01-01", fr=fr)
    assert not r2["created"] and "verified document on file" in r2["reason"]
    with pytest.raises(ValueError):
        document_api.review_document("drv-1:licence", "KINDA_OK", fr=fr)


# --- passenger api ------------------------------------------------------------

HOPS = {"COMPLETED": ["ASSIGNED", "EN_ROUTE", "AT_PICKUP", "IN_PROGRESS",
                      "COMPLETED"],
        "IN_PROGRESS": ["ASSIGNED", "EN_ROUTE", "AT_PICKUP", "IN_PROGRESS"]}


def _ride(fr, name, contact, status="COMPLETED", final=5200):
    doc = fr.get_doc({
        "doctype": "Livery Ride", "name": name, "status": "QUOTED",
        "sales_order": f"SO-{name}", "service_class": "sedan",
        "pickup_at": "2026-12-10 10:00:00",
        "pickup_address": "R. A 1", "dropoff_address": "Airport",
        "pickup_lat": 0.0, "pickup_lng": 0.0,
        "dropoff_lat": 0.0, "dropoff_lng": 0.0,
        "driver": "drv-1", "vehicle": "veh-1",
        "quoted_minor": 5000, "final_minor": final, "currency": "EUR",
        "passenger_contact": contact,
        "livery_extras": json.dumps([
            {"kind": "tolls", "amount_minor": 450}]),
    }).insert()
    for hop in HOPS.get(status, []):       # save per hop — legal path only
        doc.status = hop
        doc.save()
    return doc


def test_history_filters_to_owner_and_labels_quoted_vs_final():
    fr = fake_frappe.make_frappe()
    _ride(fr, "RIDE-1", "pax@x.com")
    _ride(fr, "RIDE-2", "other@y.com")
    _ride(fr, "RIDE-3", "pax@x.com", status="IN_PROGRESS", final=None)
    hist = passenger_api.history("pax@x.com", fr=fr)
    ids = {h["ride_id"] for h in hist}
    assert ids == {"RIDE-1", "RIDE-3"}              # no cross-passenger leak
    r3 = next(h for h in hist if h["ride_id"] == "RIDE-3")
    assert r3["amount_label"] == "quoted"           # honest: not final yet


def test_receipt_itemizes_extras_and_tip():
    fr = fake_frappe.make_frappe()
    _ride(fr, "RIDE-1", "pax@x.com")
    passenger_api.rate_ride("RIDE-1", "pax@x.com", 5, tip_minor=300, fr=fr)
    rc = passenger_api.receipt("RIDE-1", "pax@x.com", fr=fr)
    assert rc["total_minor"] == 5200 + 450 + 300
    assert "tolls" in rc["markdown"] and "Tip" in rc["markdown"]
    with pytest.raises(ValueError):
        passenger_api.receipt("RIDE-1", "other@y.com", fr=fr)   # no leak


def test_rate_ride_rules():
    fr = fake_frappe.make_frappe()
    _ride(fr, "RIDE-1", "pax@x.com", status="IN_PROGRESS")
    with pytest.raises(ValueError, match="completed"):
        passenger_api.rate_ride("RIDE-1", "pax@x.com", 5, fr=fr)
    doc = fr.get_doc("Livery Ride", "RIDE-1")
    for hop in HOPS["COMPLETED"]:
        doc.status = hop
        doc.save()
    with pytest.raises(ValueError, match="1-5"):
        passenger_api.rate_ride("RIDE-1", "pax@x.com", 7, fr=fr)
    with pytest.raises(ValueError, match="non-negative"):
        passenger_api.rate_ride("RIDE-1", "pax@x.com", 5, -100, fr=fr)
    out = passenger_api.rate_ride("RIDE-1", "pax@x.com", 4, 200, fr=fr)
    assert out["rating"] == 4 and out["tip_minor"] == 200
