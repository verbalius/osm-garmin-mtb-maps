"""Administrative boundaries as map areas.

A boundary (country, region, town ...) comes from Nominatim. It is grown by
`buffer_km` so the map overlaps neighbouring areas, but sea is cut back to
SEA_MARGIN_KM from the coast: sea costs space on the device and shows nothing
useful. Land/sea comes from Natural Earth 1:10m land polygons, which are
generalised, hence the margin.
"""
from __future__ import annotations

import json
import math
import threading
import time
import urllib.parse
import urllib.request

from shapely import STRtree, make_valid
from shapely.geometry import MultiPolygon, Polygon, mapping, shape
from shapely.ops import transform, unary_union

import blocked
import builder

SEA_MARGIN_KM = 2.0
MAX_VERTICES = 4000
LAND_URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_land.geojson"
NOMINATIM = "https://nominatim.openstreetmap.org/lookup"
NOMINATIM_REVERSE = "https://nominatim.openstreetmap.org/reverse"
# reverse-geocoding zoom for each kind of area (Nominatim: 3 = country, 5 = state/region)
LEVEL_ZOOM = {"country": 3, "region": 5}

_land_lock = threading.Lock()
_land: tuple[STRtree, list] | None = None
_cache: dict[tuple, dict] = {}


class _Log:
    """Minimal job stand-in for builder.http_download."""
    stage = ""

    def log(self, msg):
        print("[region]", msg)

    def check_cancel(self):
        pass


def _land_index() -> tuple[STRtree, list] | None:
    global _land
    with _land_lock:
        if _land is None:
            path = builder.CACHE / "ne_10m_land.geojson"
            if not path.exists():
                builder.http_download(_Log(), LAND_URL, path, timeout=300)
            polys = []
            for f in json.loads(path.read_text())["features"]:
                g = shape(f["geometry"])
                polys += list(g.geoms) if g.geom_type == "MultiPolygon" else [g]
            _land = (STRtree(polys), polys)
        return _land


_nominatim_lock = threading.Lock()
_last_call = [0.0]


def _nominatim(url: str, params: dict) -> dict:
    """GET with the 1 request/second rate the Nominatim usage policy asks for."""
    with _nominatim_lock:
        wait = 1.05 - (time.time() - _last_call[0])
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(f"{url}?{urllib.parse.urlencode(params)}",
                                     headers={"User-Agent": builder.USER_AGENT})
        try:
            return json.loads(urllib.request.urlopen(req, timeout=60).read())
        finally:
            _last_call[0] = time.time()


def _zoom_for_rank(rank: int) -> int:
    return 3 if rank <= 4 else 5 if rank <= 8 else 8 if rank <= 12 else 10 if rank <= 16 else 12


# Crimea is Ukrainian territory: show the region under its name in Ukrainian law
NAME_FIXES = {"Republic of Crimea": "Autonomous Republic of Crimea"}
UKRAINE = "R60199"


def _fix_name(name: str) -> str:
    for wrong, right in NAME_FIXES.items():
        if name.startswith(wrong):
            return right + name[len(wrong):]
    return name


def _fetch_boundaries(osm_ids: list[str]) -> list[dict]:
    data = _nominatim(NOMINATIM, {"osm_ids": ",".join(osm_ids), "format": "geojson", "polygon_geojson": 1,
                                  "polygon_threshold": 0.0003, "accept-language": "en"})
    out = []
    for f in data.get("features") or []:
        g = make_valid(shape(f["geometry"]))
        if not _polys(g):
            continue
        p = f.get("properties", {})
        osm = p.get("osm_type", "R")[0].upper() + str(p.get("osm_id"))
        out.append({"osm": osm, "name": _fix_name(p.get("name") or (p.get("display_name") or osm).split(",")[0]),
                    "full_name": _fix_name(p.get("display_name") or osm), "rank": int(p.get("place_rank") or 30), "geom": g})
    if not out:
        raise ValueError("no boundary polygon found - pick a country, region, municipality or town area")
    return out


def _polys(g) -> list[Polygon]:
    if g.is_empty:
        return []
    if g.geom_type == "Polygon":
        return [g]
    if hasattr(g, "geoms"):
        return [q for part in g.geoms for q in _polys(part)]
    return []


def _local(lon0: float, lat0: float):
    kx, ky = math.cos(math.radians(lat0)) * 111.32, 110.574
    fwd = lambda x, y, z=None: ((x - lon0) * kx, (y - lat0) * ky)  # noqa: E731
    inv = lambda x, y, z=None: (x / kx + lon0, y / ky + lat0)  # noqa: E731
    return fwd, inv


def _grow(part: Polygon, buffer_km: float, land) -> object:
    """Buffer one polygon in a local km projection; trim the sea to the margin."""
    c = part.centroid
    fwd, inv = _local(c.x, c.y)
    p = transform(fwd, part)
    grown = p.buffer(buffer_km, 16) if buffer_km > 0 else p
    if land is not None:
        tree, polys = land
        reach = transform(inv, grown.buffer(SEA_MARGIN_KM + 1))
        near = [polys[i] for i in tree.query(reach)]
        if near:
            coast = transform(fwd, unary_union([q.intersection(reach) for q in near]))
            grown = grown.intersection(coast.buffer(SEA_MARGIN_KM, 8))
        else:  # a speck of land in open sea (or land data has no island here)
            grown = p.buffer(min(buffer_km, SEA_MARGIN_KM), 16)
    return transform(inv, grown)


def trim_sea(g):
    """A drawn area without the sea farther than SEA_MARGIN_KM from the coast. A part with no
    land near it at all is kept as drawn (the land data may miss a small island)."""
    try:
        land = _land_index()
    except Exception as e:  # noqa: BLE001 - work without sea trimming
        print("[region] land polygons unavailable, sea not trimmed:", e)
        return g
    if land is None:
        return g
    tree, polys = land
    out = []
    for part in _polys(g):
        c = part.centroid
        fwd, inv = _local(c.x, c.y)
        p = transform(fwd, part)
        reach = transform(inv, p.buffer(SEA_MARGIN_KM + 1))
        near = [polys[i] for i in tree.query(reach)]
        if not near:
            out.append(part)
            continue
        coast = transform(fwd, unary_union([q.intersection(reach) for q in near]))
        kept = make_valid(p.intersection(coast.buffer(SEA_MARGIN_KM, 8)))
        out += [transform(inv, q) for q in _polys(kept) if q.area > 0.01]   # drop specks under 0.01 km²
    if not out:
        return g
    s, _ = _simplify(make_valid(unary_union(out)), MAX_VERTICES)
    return s


def _simplify(g, max_vertices: int):
    tol = 0.0002  # ~20 m
    while True:
        s = g.simplify(tol, preserve_topology=True)
        n = sum(len(p.exterior.coords) + sum(len(r.coords) for r in p.interiors) for p in _polys(s))
        if n <= max_vertices or tol > 0.05:
            return s, n
        tol *= 2


def _parse_ids(osm: str) -> list[str]:
    ids = []
    for x in osm.upper().replace(" ", "").split(","):
        if not (x[:1] in "RW" and x[1:].isdigit()):
            raise ValueError("expected OSM ids like R123456 (comma separated)")
        if x not in ids:
            ids.append(x)
    if not 1 <= len(ids) <= 12:
        raise ValueError("select 1 to 12 areas")
    return ids


ISLAND_SHARE = 0.05   # a detached part smaller than 5% of the largest part counts as a "small island"


def region(osm: str, buffer_km: float, islands: bool = False) -> dict:
    """GeoJSON MultiPolygon of one or more boundaries, merged and grown by buffer_km (sea trimmed).
    Small detached parts (islands) are left out unless islands=True."""
    ids = _parse_ids(osm)
    buffer_km = max(0.0, min(float(buffer_km), 50.0))
    key = (",".join(ids), round(buffer_km, 2), bool(islands))
    if key in _cache:
        return _cache[key]
    if any(i in blocked.BLOCKED_IDS for i in ids):
        raise blocked.BlockedArea()
    found = _fetch_boundaries(ids)
    if any(blocked.mostly_inside(b["geom"]) for b in found):
        raise blocked.BlockedArea()
    g = make_valid(unary_union([b["geom"] for b in found]))
    name = " + ".join(b["name"] for b in found)
    try:
        land = _land_index()
    except Exception as e:  # noqa: BLE001 - work without sea trimming
        print("[region] land polygons unavailable, sea not trimmed:", e)
        land = None
    parts = [_grow(p, buffer_km, land) for p in _polys(g)]
    merged = make_valid(unary_union(parts))
    clipped = False
    if buffer_km > 0 and blocked.touches(merged):
        # a border extension never reaches into Russia or Belarus; the selected areas themselves stay whole
        mask = make_valid(blocked.geometry().intersection(merged.envelope).difference(g))
        before = merged.area
        merged = make_valid(merged.difference(mask))
        clipped = before - merged.area > 1e-3   # more than ~5 km² was cut off
    merged, n = _simplify(merged, MAX_VERTICES)
    polys = [p for p in _polys(merged) if p.area > 1e-7]
    if not polys:
        raise ValueError("the boundary is empty after trimming the sea")
    km2 = lambda p: builder.polygon_area_km2(mapping(p)["coordinates"])  # noqa: E731
    sizes = [km2(p) for p in polys]
    keep = [i for i, a in enumerate(sizes) if a >= 0.05 or a == max(sizes)]   # drop slivers left by the sea trim
    polys, sizes = [polys[i] for i in keep], [sizes[i] for i in keep]
    small = [i for i, a in enumerate(sizes) if a < ISLAND_SHARE * max(sizes)]
    island_info = {"count": len(small), "km2": round(sum(sizes[i] for i in small), 1), "included": bool(islands)}
    if small and not islands:
        polys = [p for i, p in enumerate(polys) if i not in small]
    mp = MultiPolygon(polys)
    coords = mapping(mp)["coordinates"]
    coords = [[[[round(x, 6), round(y, 6)] for x, y in ring] for ring in poly] for poly in coords]
    w, s, e, n_ = mp.bounds
    out = {"osm": ",".join(b["osm"] for b in found), "name": name,
           "areas": [{"osm": b["osm"], "name": b["name"], "full_name": b["full_name"]} for b in found],
           "zoom": _zoom_for_rank(min(b["rank"] for b in found)), "buffer_km": buffer_km, "sea_margin_km": SEA_MARGIN_KM,
           "sea_trimmed": land is not None, "bbox": [w, s, e, n_], "polygon": coords,
           "vertices": n, "area_km2": round(builder.polygon_area_km2(coords), 1), "islands": island_info,
           "blocked_clipped": clipped}
    _cache[key] = out
    return out


def at_point(lat: float, lon: float, level: str) -> dict:
    """The country / region containing a point (e.g. the centre of the map view)."""
    if level not in LEVEL_ZOOM:
        raise ValueError("level must be country or region")
    if blocked.is_blocked_point(lon, lat):
        raise blocked.BlockedArea()
    d = _nominatim(NOMINATIM_REVERSE, {"lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "zoom": LEVEL_ZOOM[level],
                                       "format": "jsonv2", "accept-language": "en"})
    if "error" in d or d.get("osm_type") not in ("relation", "way"):
        raise ValueError(f"no {level} found at the map centre (open sea?) - move the map")
    osm = d["osm_type"][0].upper() + str(d["osm_id"])
    if osm in blocked.BLOCKED_IDS:
        # the point is outside Russia/Belarus (e.g. Crimea): it's Ukraine
        if level == "country":
            return {"osm": UKRAINE, "name": "Ukraine"}
        raise ValueError("no region found at the map centre - move the map")
    return {"osm": osm, "name": _fix_name(d.get("name") or d.get("display_name", ""))}


_neigh_cache: dict[tuple, list] = {}


def neighbours(osm: str, zoom: int, samples: int = 14) -> list[dict]:
    """Areas of the same level that touch the selection: reverse-geocode points
    just outside its outline. Slow-ish (1 request/second), so cached."""
    ids = _parse_ids(osm)
    zoom = int(zoom)
    key = (",".join(sorted(ids)), zoom)
    if key in _neigh_cache:
        return _neigh_cache[key]
    g = make_valid(unary_union([b["geom"] for b in _fetch_boundaries(ids)]))
    c = g.centroid
    fwd, inv = _local(c.x, c.y)
    outline = transform(fwd, g).buffer(4, 8)          # 4 km outside the border
    rings = sorted((p.exterior for p in _polys(outline)), key=lambda r: -r.length)
    total = sum(r.length for r in rings)
    pts = []
    for r in rings:                                    # sample along outlines, longest first
        k = max(1, round(samples * r.length / total)) if r.length > total * 0.05 else 0
        pts += [transform(inv, r.interpolate(i / k, normalized=True)) for i in range(k)]
    pts = pts[: samples + 2]
    # enclaves (holes in the outline, e.g. a capital inside its region)
    for poly in _polys(g):
        for hole in poly.interiors:
            hp = Polygon(hole)
            if hp.area > 1e-4:
                pts.append(hp.representative_point())
    found: dict[str, dict] = {}
    for p in pts:
        if blocked.is_blocked_point(p.x, p.y):
            continue                                   # no neighbours in Russia or Belarus
        try:
            d = _nominatim(NOMINATIM_REVERSE, {"lat": f"{p.y:.6f}", "lon": f"{p.x:.6f}", "zoom": zoom,
                                               "format": "jsonv2", "accept-language": "en"})
        except Exception:  # noqa: BLE001
            continue
        if "error" in d or d.get("osm_type") not in ("relation", "way"):
            continue                                   # sea
        o = d["osm_type"][0].upper() + str(d["osm_id"])
        if o in blocked.BLOCKED_IDS:
            continue
        if o not in ids and o not in found and int(d.get("place_rank", 30)) <= 16:
            found[o] = {"osm": o, "name": _fix_name(d.get("name") or d.get("display_name", o).split(",")[0])}
    out = sorted(found.values(), key=lambda x: x["name"])
    _neigh_cache[key] = out
    return out
