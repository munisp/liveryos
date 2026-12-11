"""Geofence zones — named polygons (airports, islands, districts) used by
pricing surcharges, affiliate blocking rules and dispatch filtering.

Pure geometry, no external deps. Coordinates are (lat, lng) floats;
polygons are lists of (lat, lng) vertices, closed implicitly.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


class ZoneError(ValueError):
    pass


def point_in_polygon(lat: float, lng: float,
                     polygon: list[tuple[float, float]]) -> bool:
    """Ray-casting on (lat, lng). Boundary points count as INSIDE
    (a driver exactly on the airport fence is at the airport)."""
    if len(polygon) < 3:
        raise ZoneError("a zone needs at least 3 vertices")
    inside = False
    n = len(polygon)
    for i in range(n):
        y1, x1 = polygon[i]
        y2, x2 = polygon[(i + 1) % n]
        # boundary check: point on the segment
        cross = (lng - x1) * (y2 - y1) - (lat - y1) * (x2 - x1)
        if abs(cross) < 1e-12 and min(x1, x2) - 1e-12 <= lng <= max(x1, x2) + 1e-12 \
                and min(y1, y2) - 1e-12 <= lat <= max(y1, y2) + 1e-12:
            return True
        if (y1 > lat) != (y2 > lat):
            xinters = (x2 - x1) * (lat - y1) / (y2 - y1) + x1
            if lng < xinters:
                inside = not inside
    return inside


@dataclass(frozen=True)
class Zone:
    name: str
    polygon: tuple                      # tuple[tuple[lat, lng], ...]
    kind: str = "district"              # airport | island | district

    def __post_init__(self):
        if len(self.polygon) < 3:
            raise ZoneError(f"zone {self.name}: need >= 3 vertices")
        if self.kind not in ("airport", "island", "district"):
            raise ZoneError(f"zone {self.name}: unknown kind {self.kind!r}")

    def contains(self, lat: float, lng: float) -> bool:
        return point_in_polygon(lat, lng, list(self.polygon))


def zone_for(lat: float, lng: float, zones: list[Zone],
             kinds: Optional[tuple] = None) -> Optional[Zone]:
    """First matching zone (airports before islands before districts —
    most specific wins). Deterministic: ties break by zone name."""
    ordered = sorted(
        (z for z in zones if kinds is None or z.kind in kinds),
        key=lambda z: ({"airport": 0, "island": 1, "district": 2}[z.kind],
                       z.name))
    for z in ordered:
        if z.contains(lat, lng):
            return z
    return None
