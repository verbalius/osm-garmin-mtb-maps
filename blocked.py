"""Russia and Belarus are disabled because of the war they started against Ukraine.

data/blocked-countries.geojson holds their outline (OpenStreetMap relations R60189 and R59065)
with Ukraine's territory (R60199) subtracted, so Crimea and other occupied areas are never
treated as Russian.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

from shapely.geometry import MultiPolygon, Polygon, box, mapping, shape
from shapely.prepared import prep
from shapely.validation import make_valid

MESSAGE = "Maps of Russia and Belarus are disabled because of the war they started against Ukraine."
COUNTRY_CODES = {"ru", "by"}
BLOCKED_IDS = {"R60189": "Russia", "R59065": "Belarus"}

_FILE = Path(__file__).resolve().parent / "data" / "blocked-countries.geojson"
_lock = threading.Lock()
_geom = None
_prepared = None


class BlockedArea(ValueError):
    """The requested area lies in Russia or Belarus."""

    def __init__(self, msg: str = MESSAGE):
        super().__init__(msg)


def geometry():
    global _geom, _prepared
    with _lock:
        if _geom is None:
            _geom = make_valid(shape(json.loads(_FILE.read_text())["geometry"]))
            _prepared = prep(_geom)
    return _geom


def _prep():
    geometry()
    return _prepared


def is_blocked_point(lon: float, lat: float) -> bool:
    from shapely.geometry import Point
    return _prep().contains(Point(lon, lat))


def touches(g) -> bool:
    return _prep().intersects(g)


def mostly_inside(g, share: float = 0.9) -> bool:
    """True when at least `share` of the area lies in Russia/Belarus."""
    if g.is_empty or not touches(g):
        return False
    return g.intersection(geometry()).area >= share * g.area


BLOCK_SHARE = 0.5   # an area more than half in Russia/Belarus is refused, not clipped


def check(g) -> dict:
    """{"blocked": refused, "clipped": a part would be cut off}."""
    if not touches(g):
        return {"blocked": False, "clipped": False}
    inside = g.intersection(geometry()).area
    if inside >= BLOCK_SHARE * g.area:
        return {"blocked": True, "clipped": False, "message": MESSAGE}
    return {"blocked": False, "clipped": inside > 1e-4}


def area_of(bbox, polygon):
    """A drawn area (bbox [w, s, e, n] or a polygon / multipolygon) as a shapely geometry."""
    from builder import as_multipolygon
    if polygon:
        return make_valid(MultiPolygon([Polygon(p[0], p[1:]) for p in as_multipolygon(polygon)]))
    return box(*[float(x) for x in bbox])


def remove_from(g):
    """The geometry without its Russian/Belarusian part (BlockedArea if little is left)."""
    if not touches(g):
        return g
    rest = make_valid(g.difference(geometry()))
    polys = [p for p in _polys(rest) if p.area > 1e-7]
    if not polys or sum(p.area for p in polys) < 0.1 * g.area:
        raise BlockedArea()
    return MultiPolygon(polys)


def _polys(g):
    if g.is_empty:
        return []
    if g.geom_type == "Polygon":
        return [g]
    return [q for part in getattr(g, "geoms", []) for q in _polys(part)]


def bbox_polygon(w: float, s: float, e: float, n: float) -> Polygon:
    return box(w, s, e, n)


def to_coords(mp: MultiPolygon) -> list:
    return [[[[round(x, 6), round(y, 6)] for x, y in ring] for ring in poly]
            for poly in mapping(mp)["coordinates"]]
