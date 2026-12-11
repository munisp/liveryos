"""GeoJSON builders for the map surfaces (dispatch board, passenger
tracking, review console ops map).

All output is RFC 7946 GeoJSON: coordinates [lng, lat] order. Stale data
is LABELED, never silently shown as live: every driver feature carries
`stale: true` once its fix is older than STALE_AFTER_SECONDS.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable

STALE_AFTER_SECONDS = 120


def _iso(dt) -> str:
    if isinstance(dt, str):
        return dt
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def fixes_to_track_geojson(fixes: Iterable, *, ride_id: str) -> dict:
    """One ride's position fixes → a LineString Feature. Fixes must carry
    lat/lng/recorded_at (PositionFix-shaped). Empty input yields an EMPTY
    LineString — the map renders 'no track yet', never a fabricated one."""
    fixes = sorted(fixes, key=lambda f: _iso(f.recorded_at))
    coords = [[f.lng, f.lat] for f in fixes]
    return {
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": coords},
        "properties": {
            "ride_id": ride_id,
            "points": len(coords),
            "first_fix": _iso(fixes[0].recorded_at) if fixes else None,
            "last_fix": _iso(fixes[-1].recorded_at) if fixes else None,
        },
    }


def drivers_geojson(fixes: Iterable, *, now: datetime) -> dict:
    """Latest fix per driver → FeatureCollection of Points with honest
    staleness labels for the dispatch map."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    features = []
    for f in fixes:
        ts = f.recorded_at
        if isinstance(ts, str):
            ts = datetime.fromisoformat(ts)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        age = (now - ts).total_seconds()
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [f.lng, f.lat]},
            "properties": {
                "driver_id": f.driver_id,
                "recorded_at": ts.isoformat(),
                "age_seconds": int(age),
                "stale": age > STALE_AFTER_SECONDS,
                "speed_kmh": getattr(f, "speed_kmh", None),
            },
        })
    return {"type": "FeatureCollection", "features": features}
