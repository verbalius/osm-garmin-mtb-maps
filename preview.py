"""Live style preview: real OSM data for a small map cell, classified with the same
rules as style/mapy and coloured with the same palette as the TYP (scripts/build_typ.py).

It approximates what mkgmap + the TYP will draw; the browser renders it with Leaflet.
Cells are 0.05 deg lon x 0.03 deg lat; data comes from the cached Geofabrik extract
(downloaded on first use), cut into 0.25 deg blocks so each cell is fast.
"""
from __future__ import annotations

import importlib
import json
import math
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import builder

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))
import build_typ  # noqa: E402

PCACHE = builder.CACHE / "preview"
CELL_W, CELL_H = 0.05, 0.03
BLOCK = 0.25
CLASSIFIER_VERSION = 12

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
_region_lock = threading.Lock()


def _lock(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


# --------------------------------------------------------------------------
# style table (reloaded so palette edits show up without restarting)
# --------------------------------------------------------------------------
# POI category -> icon shown in the UI legend (mirrors style/mapy/points)
CAT_ICON = {"water": 0x5000, "viewpoint": 0x2C04, "station": 0x2F08, "cafe": 0x2A0E,
            "bikeshop": 0x11600, "bikepark": 0x11602, "parking": 0x2F0B,
            "shelter": 0x11603, "restaurant": 0x2A00, "food": 0x2E02}


def style() -> dict:
    importlib.reload(build_typ)
    t = build_typ.style_table()
    t["poi_icons"] = {k: hex(v) for k, v in CAT_ICON.items()}
    return t


def _poi(t: dict):
    """(category, garmin code) for a tagged node/area, mirroring style/mapy/points."""
    import re
    g = t.get
    if g("natural") == "peak":
        return "always", 0x6616
    if g("natural") == "saddle" and g("name"):
        return "always", 0x6614
    if g("tourism") == "information" and g("information") == "guidepost":
        return "always", 0x4C02
    if g("amenity") in ("drinking_water", "water_point") or (g("man_made") == "water_tap" and g("drinking_water") != "no"):
        return "water", 0x5000
    if g("natural") == "spring":
        return "water", 0x6511
    if (g("man_made") == "tower" and g("tower:type") == "observation") or g("tourism") == "viewpoint":
        return "viewpoint", 0x2C04
    if g("railway") in ("station", "halt") and g("station") not in ("subway", "light_rail") and g("usage") != "tourism":
        return "station", 0x2F08
    if g("amenity") == "cafe":
        return "cafe", 0x2A0E
    if g("amenity") in ("restaurant", "fast_food", "pub", "biergarten"):
        return "restaurant", 0x2A00
    if g("shop") in ("supermarket", "convenience", "grocery", "greengrocer", "bakery", "general", "farm"):
        return "food", 0x2E02
    if g("shop") == "bicycle":
        return "bikeshop", 0x11600
    if g("amenity") == "bicycle_repair_station":
        return "bikeshop", 0x11601
    if g("leisure") == "bike_park" or ((g("leisure") or g("landuse") or g("tourism"))
                                       and re.search(r"mtb|bmx|mountain_bik|downhill|cycling|pump", g("sport", ""))):
        return "bikepark", 0x11602
    if (g("amenity") == "shelter" and g("shelter_type") not in ("public_transport", "changing_rooms")) \
            or g("tourism") in ("wilderness_hut", "alpine_hut"):
        return "shelter", 0x11603
    if g("amenity") in ("parking", "parking_entrance") and g("access") not in ("private", "no") \
            and g("parking") != "underground":
        return "parking", 0x2F0B
    return None


# --------------------------------------------------------------------------
# data
# --------------------------------------------------------------------------
class _Shim:
    """Minimal stand-in for builder.Job so the Geofabrik helpers can be reused."""

    def __init__(self, bbox):
        self.params = SimpleNamespace(bbox=list(bbox), polygon=None)
        self.stage, self.progress = "preview", 0.0

    def log(self, msg):
        print("[preview]", msg)

    def check_cancel(self):
        pass


def _osmium(*args):
    r = subprocess.run([builder.which("osmium"), *map(str, args)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if r.returncode:
        raise RuntimeError("osmium failed: " + (r.stderr.strip().splitlines() or ["?"])[-1])


def _region_pbfs(bbox) -> list[Path]:
    """Cached regional Geofabrik extracts covering bbox (downloaded if missing): several near a
    border, never a continent-sized file."""
    with _region_lock:
        shim = _Shim(bbox)
        gdir = builder.CACHE / "geofabrik"
        gdir.mkdir(exist_ok=True)
        out = []
        for region in builder.pick_geofabrik_regions(shim):
            pbf = gdir / f"{region['id'].replace('/', '_')}-latest.osm.pbf"
            if not pbf.exists():
                builder.http_download(shim, region["urls"]["pbf"], pbf, timeout=3600)
            out.append(pbf)
        return out


def _block(bx: int, by: int) -> Path:
    key = f"{bx}_{by}"
    out = PCACHE / "blocks" / f"{key}.osm.pbf"
    with _lock("block" + key):
        if out.exists():
            return out
        out.parent.mkdir(parents=True, exist_ok=True)
        w, s = bx * BLOCK, by * BLOCK
        bb = (w, s, w + BLOCK, s + BLOCK)
        srcs = _region_pbfs(bb)
        tmp = out.with_name(f"{key}.tmp.osm.pbf")      # renamed when complete: a stopped server leaves no half file
        parts = []
        for i, src in enumerate(srcs):
            part = tmp if len(srcs) == 1 else out.with_name(f"{key}.part{i}.osm.pbf")
            _osmium("extract", "-b", f"{bb[0]},{bb[1]},{bb[2]},{bb[3]}", "--strategy=smart",
                    "--overwrite", "-o", part, src)
            parts.append(part)
        if len(parts) > 1:      # near a border: merge, keeping the newest version of shared objects
            merged = out.with_name(f"{key}.merged.osm.pbf")
            _osmium("merge", "--overwrite", "-o", merged, *parts)
            _osmium("time-filter", "--overwrite", "-o", tmp, merged)
            for f in (*parts, merged):
                f.unlink(missing_ok=True)
        tmp.replace(out)
        return out


def _contours_block(bx: int, by: int) -> Path | None:
    key = f"{bx}_{by}"
    out = PCACHE / "contours" / f"{key}.osm.pbf"
    with _lock("cont" + key):
        if out.exists():
            return out if out.stat().st_size else None
        out.parent.mkdir(parents=True, exist_ok=True)
        cmd = builder.pyhgtmap_cmd()
        if not cmd:
            return None
        w, s = bx * BLOCK, by * BLOCK
        hgt = builder.CACHE / "hgt"
        hgt.mkdir(exist_ok=True)
        tmp = PCACHE / "contours" / f"tmp_{key}"
        try:
            subprocess.run(cmd + [f"--area={w}:{s}:{w + BLOCK}:{s + BLOCK}", "--step=20",
                                  "--line-cat=200,100", "--sources=view1,view3",
                                  f"--hgtdir={hgt}", "--pbf", "--no-zero-contour",
                                  "--simplifyContoursEpsilon=0.00005", "--max-nodes-per-tile=0",
                                  f"--output-prefix={tmp}"],
                           check=True, capture_output=True, timeout=1800, cwd=PCACHE)
            files = list(out.parent.glob(f"tmp_{key}*.osm.pbf"))
            files[0].rename(out)
            for f in files[1:]:
                f.unlink()
            return out
        except Exception as e:  # noqa: BLE001
            print("[preview] contours failed:", e)
            out.write_bytes(b"")
            return None


def _export(pbf: Path, bbox, geom_types: str) -> list[dict]:
    """osmium extract + export -> list of GeoJSON features (with type/id)."""
    tmp = pbf.parent / f"cut_{threading.get_ident()}_{pbf.stem}.osm.pbf"
    try:
        _osmium("extract", "-b", ",".join(map(str, bbox)), "--strategy=smart", "--overwrite", "-o", tmp, pbf)
        r = subprocess.run([builder.which("osmium"), "export", str(tmp), "-f", "geojsonseq",
                            "-a", "type,id", f"--geometry-types={geom_types}", "-x", "print_record_separator=false"],
                           check=True, capture_output=True, text=True)
        feats = [json.loads(l) for l in r.stdout.splitlines() if l.strip()]
        rels = subprocess.run([builder.which("osmium"), "cat", "-f", "opl", str(tmp)],
                              check=True, capture_output=True, text=True).stdout
        return feats, rels
    finally:
        tmp.unlink(missing_ok=True)


# --------------------------------------------------------------------------
# classification (mirrors style/mapy)
# --------------------------------------------------------------------------
def _poly_type(t: dict) -> int | None:
    g = t.get
    if g("building", "no") != "no":
        return 0x13
    if g("natural") == "water" or g("waterway") == "riverbank" or g("landuse") in ("reservoir", "basin"):
        return 0x3C
    if g("natural") in ("wetland", "marsh", "mud"):
        return 0x51
    if g("natural") in ("beach", "sand"):
        return 0x53
    if g("natural") == "glacier":
        return 0x4D
    if g("leisure") in ("park", "playground"):
        return 0x17
    if g("leisure") == "garden":
        return 0x20
    if g("leisure") == "golf_course":
        return 0x18
    if g("leisure") in ("pitch", "sports_centre", "stadium", "track", "recreation_ground", "ice_rink"):
        return 0x19
    if g("amenity") in ("parking",):
        return 0x05
    if g("amenity") in ("school", "university", "college", "kindergarten"):
        return 0x0A
    if g("amenity") in ("hospital", "clinic"):
        return 0x0B
    if g("landuse") in ("cemetery",) or g("amenity") == "grave_yard":
        return 0x1A
    if g("highway") == "pedestrian" or g("place") == "square":
        return 0x25
    lu = g("landuse")
    return {
        "forest": 0x50, "wood": 0x50, "meadow": 0x1C, "grass": 0x1C, "greenfield": 0x1C,
        "village_green": 0x15, "residential": 0x10, "commercial": 0x0F, "retail": 0x12,
        "industrial": 0x0C, "construction": 0x0C, "quarry": 0x0C, "farmyard": 0x26, "farm": 0x26,
        "allotments": 0x4E, "orchard": 0x4E, "vineyard": 0x4E, "military": 0x04,
        "recreation_ground": 0x19,
    }.get(lu) or {"wood": 0x50, "scrub": 0x4F, "grassland": 0x1C, "heath": 0x1C}.get(g("natural"))


PAVED = {"asphalt", "paved", "concrete", "paving_stones", "sett", "concrete:plates", "concrete:lanes",
         "chipseal", "metal", "wood"}
NO_BIKE_MAJOR = {"motorway", "motorway_link", "trunk", "trunk_link"}
BIKE_OK = {"yes", "designated", "permissive"}
LANE_KEYS = ("cycleway", "cycleway:both", "cycleway:left", "cycleway:right")
NO_ENTRY = {"no", "private", "permit", "forbidden"}


def _no_entry(tags: dict) -> bool:
    """A reserve you may not enter without a permit (ordinary parks and reserves get no border)."""
    return (tags.get("boundary") in ("protected_area", "national_park") or tags.get("leisure") == "nature_reserve") \
        and (tags.get("access") in NO_ENTRY or tags.get("foot") in NO_ENTRY - {"forbidden"})


ON_TRAIL = {"tertiary", "tertiary_link", "unclassified", "residential", "living_street", "road", "minor", "service",
            "track", "cycleway", "path", "footway", "bridleway"}
BUSY = ("proposed", "construction", "disused", "abandoned", "razed")


def _bike_overlays(t: dict) -> list[int]:
    """Bike lane / no-bikes overlay types for a highway (same rules as style/mapy/lines)."""
    g = t.get
    hw = g("highway", "")
    if not hw or any(b in hw for b in BUSY):
        return []
    out = []
    if any(g(k, "") in ("lane", "track", "opposite_lane", "opposite_track") for k in LANE_KEYS):
        out.append(0x10E09)
    if g("bicycle") not in BIKE_OK:
        major = hw.split("_")[0] in ("motorway", "trunk", "primary", "secondary")
        if hw in NO_BIKE_MAJOR or g("motorroad") == "yes" or (major and g("bicycle") == "no"):
            out.append(0x10E0A)
        elif not major and (g("bicycle") in ("no", "use_sidepath") or g("access") in ("no", "private")):
            out.append(0x10E0B)
    return out


ROADS = {"motorway": 0x01, "motorway_link": 0x09, "trunk": 0x02, "trunk_link": 0x09,
         "primary": 0x03, "primary_link": 0x08, "secondary": 0x04, "secondary_link": 0x08,
         "tertiary": 0x05, "tertiary_link": 0x08, "unclassified": 0x06, "residential": 0x06,
         "living_street": 0x06, "road": 0x06, "minor": 0x06, "service": 0x07,
         "cycleway": 0x11, "construction": 0x10C06,
         "path": 0x16, "footway": 0x16, "bridleway": 0x16, "steps": 0x16, "pedestrian": 0x16,
         "trail": 0x16, "corridor": 0x16, "platform": 0x16}


def _line_type(t: dict) -> int | None:
    g = t.get
    hw = g("highway")
    if hw == "track":
        tt = g("tracktype")
        return 0x0E if tt in ("grade1", "grade2") else 0x0F if tt in ("grade4", "grade5") else 0x0A
    if hw in ROADS:
        if hw == "path":
            if g("bicycle") in ("designated", "official", "permissive") and g("surface") in PAVED:
                return 0x11
            if any(g(k) for k in ("mtb:scale", "mtb:scale:imba")) or \
                    g("bicycle") in ("designated", "yes", "permissive") or \
                    g("trail_visibility") in ("excellent", "good"):
                return 0x13         # known singletrack
        return ROADS[hw]
    if g("railway") in ("rail", "tram", "light_rail", "narrow_gauge", "subway", "preserved", "disused") \
            and g("tunnel") != "yes":
        return 0x14
    ww = g("waterway")
    if ww in ("river", "canal"):
        return 0x26 if g("intermittent") == "yes" else 0x1F
    if ww in ("stream", "drain", "ditch"):
        return 0x26 if g("intermittent") == "yes" else 0x18
    if g("power") == "line":
        return 0x29
    if g("route") == "ferry":
        return 0x1A
    if g("contour") == "elevation":
        return {"elevation_minor": 0x20, "elevation_medium": 0x21}.get(g("contour_ext"), 0x22)
    return None


def _opl_tags(s: str) -> dict:
    out = {}
    if not s:
        return out
    for kv in s.split(","):
        if "=" in kv:
            k, v = kv.split("=", 1)
            out[_opl_unesc(k)] = _opl_unesc(v)
    return out


def _opl_unesc(s: str) -> str:
    if "%" not in s:
        return s
    out, i = [], 0
    while i < len(s):
        if s[i] == "%":
            j = s.index("%", i + 1)
            out.append(chr(int(s[i + 1:j], 16)))
            i = j + 1
        else:
            out.append(s[i]); i += 1
    return "".join(out)


CAMINO_NAME = builder.CAMINO_NAME
MARK_TYPE = {"shell": 0x11604, "red": 0x11605, "blue": 0x11606, "green": 0x11607, "yellow": 0x11608,
             "other": 0x11609, "cycle": 0x1160A}      # as in style/mapy/points
MARK_COLOUR = {"red": "#D7141A", "blue": "#1E3FB4", "green": "#16901D", "yellow": "#E8B800", "other": "#8E44AD",
               "cycle": "#E04BD6"}


def _route_info(opl: str) -> tuple[dict, set]:
    """way id -> route flags, plus way ids on protected-area outlines."""
    import re
    info: dict[int, dict] = {}
    protected: set[int] = set()
    colours = [n for n, _ in build_typ.TRAIL_COLOURS]
    for line in opl.splitlines():
        if not line.startswith("r"):
            continue
        parts = {p[0]: p[1:] for p in line.split(" ") if p}
        tags = _opl_tags(parts.get("T", ""))
        members = [m for m in parts.get("M", "").split(",") if m.startswith("w")]
        ways = [(int(m[1:].split("@")[0]), m.split("@", 1)[1] if "@" in m else "") for m in members]
        g = tags.get
        if g("type") in ("multipolygon", "boundary") and _no_entry(tags):
            protected.update(w for w, role in ways if role in ("outer", ""))
            continue
        if g("type") != "route" or g("state") == "proposed":
            continue
        route = g("route")
        osmc = g("osmc:symbol", "")
        flags = {}
        name = g("name", "")
        camino = route in ("hiking", "foot", "walking") and g("pilgrimage") != "no" and (
            g("pilgrimage") or "shell" in osmc or re.search(CAMINO_NAME, name))
        if camino:
            flags["camino"] = name
        elif route in ("hiking", "foot", "walking"):
            if "_backslash" in osmc or re.search(r"(^|\W)NS ", g("name", "")) or \
                    re.search(r"(?i)nau.n. stezka", g("name", "")) or g("educational") == "yes":
                flags["edu"] = True
            col = None
            if g("pilgrimage") != "yes" and not re.search(r"_(backslash|heart)", osmc):
                for c in colours:
                    if osmc.startswith(c + ":") or (not osmc and g("colour") == c):
                        col = c
                        break
            if col:
                flags["col"] = col
            elif "_backslash" not in osmc:
                flags["other"] = g("ref") or g("name", "")
        elif route in ("bicycle", "mtb"):
            flags["cycle"] = g("ref", "")
        elif route == "piste":
            flags["ski"] = True
        mark = builder.trail_mark(tags)     # plate or shell placed along the route, as in the build
        for w, _ in ways:
            d = info.setdefault(w, {"cols": set()})
            if mark:
                d.setdefault("marks", set()).add(mark)
            if "col" in flags:
                d["cols"].add(flags["col"])
            for k in ("edu", "ski"):
                if flags.get(k):
                    d[k] = True
            if "other" in flags:
                d.setdefault("other", flags["other"])
            if "camino" in flags:
                d.setdefault("camino", flags["camino"])
            if "cycle" in flags:
                refs = d.setdefault("cycle", [])
                if flags["cycle"] and flags["cycle"] not in refs:
                    refs.append(flags["cycle"])
    return info, protected


def _round(coords):
    if isinstance(coords[0], (int, float)):
        return [round(coords[0], 5), round(coords[1], 5)]
    return [_round(c) for c in coords]


def build_cell(cx: int, cy: int) -> dict:
    w, s = round(cx * CELL_W, 6), round(cy * CELL_H, 6)
    bbox = (w, s, round(w + CELL_W, 6), round(s + CELL_H, 6))
    bx, by = math.floor(w / BLOCK), math.floor(s / BLOCK)
    t0 = time.time()
    feats, opl = _export(_block(bx, by), bbox, "point,linestring,polygon")
    routes, protected = _route_info(opl)
    names = [n for n, _ in build_typ.TRAIL_COLOURS]

    polys, lines, overlays, labels = [], [], [], []
    marks: dict[tuple, list] = {}      # (kind, route number) -> lines of that route in the cell
    for f in feats:
        p, g = f["properties"], f["geometry"]
        fid = f"{p.get('@type', '?')[0]}{p.get('@id')}"
        gt = g["type"]
        poi = _poi(p)
        if poi and gt != "LineString":
            if gt == "Point":
                pc = g["coordinates"]
            else:  # area -> centre of its outer ring
                ring = g["coordinates"][0] if gt == "Polygon" else g["coordinates"][0][0]
                pc = [sum(c[0] for c in ring) / len(ring), sum(c[1] for c in ring) / len(ring)]
            name = p.get("name", "")
            if poi[1] == 0x6616 and p.get("ele"):
                name = f"{name} {p['ele']}".strip()
            labels.append({"k": "poi", "cat": poi[0], "i": hex(poi[1]), "n": name, "c": _round(pc), "id": fid})
        if gt == "Point":
            if p.get("name") and p.get("place") in ("city", "town", "village", "suburb", "hamlet", "neighbourhood",
                                                   "quarter", "locality", "isolated_dwelling"):
                labels.append({"k": "place", "r": p["place"], "n": p["name"], "c": _round(g["coordinates"])})
            continue
        if gt in ("Polygon", "MultiPolygon"):
            t = _poly_type(p)
            if t:
                polys.append({"id": fid, "t": hex(t), "g": {"type": gt, "coordinates": _round(g["coordinates"])}})
            if _no_entry(p):
                rings = g["coordinates"] if gt == "Polygon" else [r for poly in g["coordinates"] for r in poly]
                for i, ring in enumerate(rings):
                    overlays.append({"id": f"{fid}p{i}", "t": hex(0x10E08), "c": _round(ring)})
            continue
        # LineString (ways)
        t = _line_type(p)
        wid = int(p.get("@id", 0)) if p.get("@type") == "way" else None
        coords = _round(g["coordinates"])
        r = routes.get(wid) if wid is not None else None
        if t == 0x16 and p.get("highway") == "path" and r and r.get("cycle") is not None:
            t = 0x13                # part of a bike route: a known singletrack
        if t and r and (r["cols"] or r.get("camino") is not None) and p.get("highway") in ON_TRAIL:
            t = 0x12                # thin grey: the trail colour on top replaces this stretch of road
        if t:
            lab = p.get("name") or p.get("ref") or ""
            if t in (0x20, 0x21, 0x22):
                lab = ""
            lines.append({"id": fid, "t": hex(t), "c": coords, **({"n": lab} if lab and t <= 0x07 else {})})
            for ot in _bike_overlays(p):
                overlays.append({"id": f"{fid}k{ot:x}", "t": hex(ot), "c": coords})
        if wid is None:
            continue
        if wid in protected:
            overlays.append({"id": fid + "p", "t": hex(0x10E08), "c": coords})
        if not r:
            continue
        cols = sorted(r["cols"], key=names.index)
        k = len(cols)
        for lane, c in enumerate(cols):
            overlays.append({"id": f"{fid}h{c}", "t": hex(build_typ.trail_type(names.index(c), lane, k)), "c": coords})
        if r.get("edu"):
            overlays.append({"id": fid + "e", "t": hex(0x10E07), "c": coords})
        if r.get("cycle") is not None:
            overlays.append({"id": fid + "b", "t": hex(0x10E05), "c": coords})
        for m in r.get("marks", ()):
            marks.setdefault(m, []).append(coords)
        if r.get("camino") is not None and not cols:      # sharing a marked trail: the trail keeps its colour
            overlays.append({"id": fid + "j", "t": hex(0x10E0C), "c": coords})
        if not cols and "other" in r:
            overlays.append({"id": fid + "o", "t": hex(0x10E04), "c": coords})
        if r.get("ski"):
            overlays.append({"id": fid + "s", "t": hex(0x10E06), "c": coords})

    # contours
    cpbf = _contours_block(bx, by)
    if cpbf:
        cfeats, _ = _export(cpbf, bbox, "linestring")
        for f in cfeats:
            p = f["properties"]
            t = _line_type(p)
            if t:
                lines.append({"id": f"c{p.get('@id')}", "t": hex(t), "c": _round(f["geometry"]["coordinates"]),
                              "ele": p.get("ele")})
    order = sorted(marks.items(), key=lambda kv: (kv[0][0] != "shell", -len(kv[1])))
    for i, ((kind, ref), pt) in enumerate(builder.place_marks(order)):
        if ref and kind in MARK_COLOUR:     # the number on a plate in the trail colour
            labels.append({"k": "route", "n": ref, "col": MARK_COLOUR[kind], "c": _round(list(pt))})
        else:
            labels.append({"k": "poi", "cat": "always", "i": hex(MARK_TYPE[kind]), "n": ref, "c": _round(list(pt)),
                           "id": f"m{cx},{cy},{i}"})
    print(f"[preview] cell {cx},{cy}: {len(polys)} areas, {len(lines)} lines, "
          f"{len(overlays)} overlays in {time.time() - t0:.1f}s")
    return {"bbox": bbox, "polygons": polys, "lines": lines, "overlays": overlays, "labels": labels}


def cell(cx: int, cy: int) -> bytes:
    import blocked
    w, s = cx * CELL_W, cy * CELL_H
    if blocked.mostly_inside(blocked.bbox_polygon(w, s, w + CELL_W, s + CELL_H), 0.99):
        raise blocked.BlockedArea()
    key = f"v{CLASSIFIER_VERSION}_{cx}_{cy}"
    path = PCACHE / "cells" / f"{key}.json"
    with _lock("cell" + key):
        if path.exists():
            return path.read_bytes()
        data = json.dumps(build_cell(cx, cy), separators=(",", ":")).encode()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return data
