"""Bench surface for the map surfaces (Phase AT).

    GET /api/method/livery_core.api.geo_api.dispatch_map
    GET /api/method/livery_core.api.geo_api.ride_track

GeoJSON comes from the PositionStore (position_ingest). When no position
pipeline is wired the endpoints return an EMPTY FeatureCollection with
`positions_wired: false` — the map renders "no live data", never fake pins.
"""

from __future__ import annotations

from datetime import datetime, timezone

from ..geo.tracks import drivers_geojson, fixes_to_track_geojson


def _import_frappe(fr):
    if fr is not None:
        return fr
    from ..bench_compat import bench  # noqa: PLC0415 — bench only
    return bench()


def dispatch_map(*, fr=None, store=None, now=None) -> dict:
    """All drivers' latest fixes as a FeatureCollection with staleness
    labels (stale: true once a fix is older than 120s). `store=None`
    means the ingest pipeline is not wired — honest empty map."""
    fr = _import_frappe(fr)
    now = now or datetime.now(timezone.utc)
    if store is None:
        return {"type": "FeatureCollection", "features": [],
                "positions_wired": False}
    fc = drivers_geojson(store.all_latest(), now=now)
    fc["positions_wired"] = True
    return fc


def ride_track(ride_id: str, *, fr=None, store=None,
               device_id: str = None) -> dict:
    """One ride's track as a LineString Feature. The ride's assigned
    device supplies the fixes; no device yet → empty LineString, honestly
    labeled."""
    fr = _import_frappe(fr)
    if store is None:
        return {"type": "Feature",
                "geometry": {"type": "LineString", "coordinates": []},
                "properties": {"ride_id": ride_id, "points": 0,
                               "positions_wired": False}}
    device = device_id
    if device is None:
        ride = fr.get_doc("Livery Ride", ride_id)
        device = getattr(ride, "vehicle", None) if ride else None
    fixes = store.history(device) if device else []
    feat = fixes_to_track_geojson(fixes, ride_id=ride_id)
    feat["properties"]["positions_wired"] = True
    return feat
