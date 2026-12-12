"""Map build pipeline: OSM data -> (contours) -> splitter -> mkgmap -> gmapsupp.img"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
import zlib
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TOOLS = ROOT / "tools"
MKGMAP = TOOLS / "mkgmap" / "mkgmap.jar"
SPLITTER = TOOLS / "splitter" / "splitter.jar"
STYLE_DIR = ROOT / "style"
TRANSLIT = ROOT / "data" / "translit"     # Cyrillic -> Latin tables that replace mkgmap's (scripts/build_translit.py)
TYP_TXT = STYLE_DIR / "mapy-typ.txt"
CACHE = ROOT / "cache"
JOBS_DIR = ROOT / "output"

USER_AGENT = "osm-garmin-mtb-maps/0.1 (+https://github.com/verbalius/osm-garmin-mtb-maps)"
# overpass-api.de bans the stock "Python-urllib" User-Agent, so always send our own.
OVERPASS_UA = USER_AGENT
OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]
# never download from Russian domains
BLOCKED_TLDS = (".ru", ".xn--p1ai", ".su")


def blocked_host(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")
    return host.endswith(BLOCKED_TLDS)


if os.environ.get("OVERPASS_URL"):
    if blocked_host(os.environ["OVERPASS_URL"]):
        print("OVERPASS_URL ignored: downloads from Russian domains are not allowed")
    else:
        OVERPASS_ENDPOINTS.insert(0, os.environ["OVERPASS_URL"])
GEOFABRIK_INDEX = "https://download.geofabrik.de/index-v1.json"

# Above this size Overpass gets slow / refuses; use a Geofabrik extract instead.
OVERPASS_MAX_KM2 = 4000
HARD_MAX_KM2 = 250_000

JAVA_MEM = os.environ.get("JAVA_MEM", "4g")

# Selectable POI categories: key -> (label, on by default). Keys map to
# mkgmap:option:poi_<key> in style/mapy/points.
POI_CATEGORIES = {
    "water": ("Drinking water & springs", True),
    "viewpoint": ("Viewpoints & lookout towers", True),
    "station": ("Train stations", True),
    "cafe": ("Cafés", True),
    "restaurant": ("Restaurants", True),
    "food": ("Groceries (supermarkets, shops, bakeries)", True),
    "bikeshop": ("Bike shops & repair stations", True),
    "bikepark": ("Bike parks (MTB / BMX / pump tracks)", True),
    "parking": ("Parking lots", False),
    "shelter": ("Shelters & huts", True),
}
DEFAULT_POIS = [k for k, (_, on) in POI_CATEGORIES.items() if on]
CPUS = max(1, (os.cpu_count() or 2) - 1)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def bbox_area_km2(w: float, s: float, e: float, n: float) -> float:
    r = 6371.0
    return abs(math.radians(e - w) * (math.sin(math.radians(n)) - math.sin(math.radians(s)))) * r * r


def as_multipolygon(geom: list) -> list:
    """Normalise a drawn ring [[x, y], ...] or a GeoJSON Polygon/MultiPolygon
    coordinate list to MultiPolygon coordinates [[[[x, y], ...] outer, holes...], ...]."""
    if not geom:
        return []
    if isinstance(geom[0][0], (int, float)):
        return [[geom]]
    if isinstance(geom[0][0][0], (int, float)):
        return [geom]
    return geom


def merge_selection(polygon: list | None, shapes: list | None) -> list | None:
    """One outline from boundary areas (MultiPolygon coords) and drawn shapes ([{kind, ring}]):
    their union as MultiPolygon coords, or None when there is nothing. The sea is trimmed from
    drawn shapes to 2 km off the coast, as for boundaries."""
    from shapely.geometry import MultiPolygon, Polygon
    from shapely.ops import unary_union
    from shapely.validation import make_valid
    parts = []
    if polygon:
        parts += [make_valid(Polygon(p[0], p[1:])) for p in as_multipolygon(polygon)]
    drawn = []
    for s in shapes or []:
        ring = s.get("ring") if isinstance(s, dict) else s
        try:
            ring = [(float(x), float(y)) for x, y in ring]
        except (TypeError, ValueError):
            raise ValueError("invalid drawn shape") from None
        if len(ring) < 3:
            raise ValueError("a drawn shape needs at least 3 corners")
        drawn.append(make_valid(Polygon(ring)))
    if drawn:   # drawn shapes lose the sea farther than 2 km from the coast (boundaries already have)
        import region
        parts.append(region.trim_sea(make_valid(unary_union(drawn))))
    if not parts:
        return None
    u = make_valid(unary_union(parts))
    polys = [g for g in (u.geoms if hasattr(u, "geoms") else [u]) if g.geom_type == "Polygon" and g.area > 0]
    polys += [q for g in (u.geoms if hasattr(u, "geoms") else []) if g.geom_type == "MultiPolygon" for q in g.geoms]
    if not polys:
        raise ValueError("the selected area is empty")
    return [[[[round(x, 6), round(y, 6)] for x, y in ring.coords] for ring in [p.exterior, *p.interiors]]
            for p in polys]


def overlapping_shapes(shapes: list | None) -> list[dict]:
    """Groups of drawn shapes that overlap, each as one outline to replace them with:
    [{"members": [indices], "ring": [[lon, lat], ...]}]. A group whose union would enclose a hole
    is left alone (one ring can't describe it)."""
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    from shapely.validation import make_valid
    geoms = []
    for s in shapes or []:
        try:
            geoms.append(make_valid(Polygon([(float(x), float(y)) for x, y in s["ring"]])))
        except (TypeError, ValueError, KeyError):
            return []
    n = len(geoms)
    parent = list(range(n))
    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(n):
        for k in range(i + 1, n):
            if geoms[i].intersection(geoms[k]).area > 0:      # sharing only an edge or a corner isn't overlapping
                parent[find(i)] = find(k)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    out = []
    for members in groups.values():
        if len(members) < 2:
            continue
        u = make_valid(unary_union([geoms[i] for i in members])).simplify(0)   # drop collinear corners
        if u.geom_type != "Polygon" or u.interiors:
            continue
        out.append({"members": members, "ring": [[round(x, 6), round(y, 6)] for x, y in u.exterior.coords[:-1]]})
    return out


def _ring_area(ring: list) -> float:
    R, rad, a = 6371.0, math.pi / 180, 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        a += (x2 - x1) * rad * (2 + math.sin(y1 * rad) + math.sin(y2 * rad))
    return abs(a) * R * R / 2


def polygon_area_km2(geom: list) -> float:
    """Area of a ring / polygon / multipolygon in lon/lat on a sphere (holes subtracted)."""
    return sum(_ring_area(p[0]) - sum(_ring_area(h) for h in p[1:]) for p in as_multipolygon(geom))


def params_area_km2(p) -> float:
    return polygon_area_km2(p.polygon) if p.polygon else bbox_area_km2(*p.bbox)


def write_poly(geom: list, path: Path):
    """Osmosis .poly file - understood by osmium, splitter, pyhgtmap and mkgmap --dem-poly."""
    lines, k = ["area"], 0
    for poly in as_multipolygon(geom):
        for i, ring in enumerate(poly):
            k += 1
            if ring[0] == ring[-1]:
                ring = ring[:-1]
            lines.append(f"{'!' if i else ''}{k}")
            lines += [f"   {x:.7f}   {y:.7f}" for x, y in ring + ring[:1]]
            lines.append("END")
    lines += ["END", ""]
    path.write_text("\n".join(lines))


POLY_CHECK = ROOT / "scripts" / "PolyCheck.java"


def _java_rejects(java: str, path: Path) -> list[int]:
    """Indices of the .poly sections that splitter/mkgmap would refuse (see scripts/PolyCheck.java)."""
    try:
        compiled = POLY_CHECK.with_suffix(".class").exists()       # the Docker image ships it compiled
        cmd = [java, "-cp", str(POLY_CHECK.parent), "PolyCheck"] if compiled else [java, str(POLY_CHECK)]
        out = subprocess.run(cmd + [str(path)], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if out.returncode:
        return []                      # can't check: let the tools report it themselves
    return [int(i) for i, ok in (line.split() for line in out.stdout.splitlines() if line.strip()) if ok != "true"]


def write_java_poly(java: str, geom: list, path: Path, job: "Job | None" = None) -> Path:
    """A .poly file for splitter and mkgmap. They load each ring as a java.awt.geom.Area and stop
    ("possibly self-intersecting") when Java can't represent it as one loop, which happens for some
    valid, long rings such as sea-trimmed coasts. Those rings are simplified until Java accepts them
    (the detailed outline is still used to crop the data)."""
    from shapely.geometry import Polygon
    rings = [list(r) for poly in as_multipolygon(geom) for r in poly]
    shape = [len(poly) for poly in as_multipolygon(geom)]
    def write():
        it = iter(rings)
        write_poly([[next(it) for _ in range(k)] for k in shape], path)
    write()
    bad, tol, fixed = _java_rejects(java, path), 0.001, set()
    while bad:
        for i in bad:
            g = Polygon(rings[i])
            g = g.simplify(tol, preserve_topology=True) if tol <= 0.08 else g.convex_hull
            rings[i] = [list(c) for c in g.exterior.coords]
            fixed.add(i)
        write()
        if tol > 0.08:
            break
        bad, tol = _java_rejects(java, path), tol * 2
    if fixed and job:
        job.log(f"note: simplified {len(fixed)} outline ring(s) slightly for splitter/mkgmap (Java polygon limits)")
    return path


def poly_sample_points(geom: list, limit: int = 400) -> list[tuple[float, float]]:
    pts = [(x, y) for poly in as_multipolygon(geom) for x, y in poly[0]]
    step = max(1, len(pts) // limit)
    return pts[::step]


def tidy_paths(text: str) -> str:
    """Shorten local paths for display: project dir -> '.', home dir -> '~' (no username in the UI)."""
    return text.replace(str(ROOT), ".").replace(str(Path.home()), "~") if text else text


def which(cmd: str) -> str | None:
    p = shutil.which(cmd)
    if p:
        return p
    for extra in ("/opt/homebrew/bin", "/usr/local/bin"):
        cand = Path(extra) / cmd
        if cand.exists():
            return str(cand)
    return None


def pyhgtmap_cmd() -> list[str] | None:
    exe = Path(sys.executable).with_name("pyhgtmap")
    if exe.exists():
        return [str(exe)]
    p = which("pyhgtmap")
    return [p] if p else None


_version: dict | None = None


def app_version() -> dict:
    """Version from pyproject.toml plus the git commit (APP_COMMIT / APP_DATE in Docker, git locally)."""
    global _version
    if _version is None:
        import tomllib
        try:
            ver = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
        except Exception:  # noqa: BLE001
            ver = "?"
        commit, date = os.environ.get("APP_COMMIT", ""), os.environ.get("APP_DATE", "")
        if not commit and which("git") and (ROOT / ".git").exists():
            try:
                out = subprocess.run([which("git"), "log", "-1", "--format=%h %cs"], cwd=ROOT,
                                     capture_output=True, text=True, timeout=5).stdout.split()
                commit, date = (out + ["", ""])[:2]
            except Exception:  # noqa: BLE001
                pass
        tool = lambda link: (TOOLS / link).resolve().name.split("-")[-1] if (TOOLS / link).exists() else None  # noqa: E731
        _version = {"version": ver, "commit": commit[:12], "date": date,
                    "mkgmap": tool("mkgmap"), "splitter": tool("splitter")}
    return _version


def tool_status() -> dict:
    java = which("java")
    java_ver = None
    if java:
        try:
            out = subprocess.run([java, "-version"], capture_output=True, text=True, timeout=20)
            java_ver = (out.stderr or out.stdout).splitlines()[0]
        except Exception:  # noqa: BLE001
            pass
    return {
        "java": java_ver,
        "mkgmap": MKGMAP.exists(),
        "splitter": SPLITTER.exists(),
        "pyhgtmap": pyhgtmap_cmd() is not None,
        "osmium": which("osmium") is not None,
        "app": app_version(),
        "poi_categories": [{"key": k, "label": l, "default": d} for k, (l, d) in POI_CATEGORIES.items()],
        "overpass_max_km2": OVERPASS_MAX_KM2,
        "hard_max_km2": HARD_MAX_KM2,
    }


class Cancelled(Exception):
    pass


# --------------------------------------------------------------------------
# Job model
# --------------------------------------------------------------------------
def auto_family_id(name: str) -> int:
    """A family ID of its own for each map name, 1000..60999.

    The tiles are numbered from it (family*1000+1 ...). Two maps on the device with the same family ID have the same
    tile numbers, and the Garmin then shows only one of them, or neither. A rebuild of a map with the same name keeps
    its ID, so it replaces the old file's map instead of appearing twice."""
    return 1000 + zlib.crc32(name.strip().lower().encode()) % 60000


@dataclass
class JobParams:
    bbox: list[float]                 # [west, south, east, north]
    name: str = "OSM Mapy"
    source: str = "auto"              # auto | overpass | geofabrik
    contours: bool = True
    contour_step: int = 20
    hillshade: bool = True
    routing: bool = True
    unicode: bool = False             # Unicode labels; the Edge MTB and others hide such maps
    family_id: int | None = None      # None/0 = automatic, from the map name
    pois: list[str] = field(default_factory=lambda: list(DEFAULT_POIS))
    polygon: list | None = None       # optional outline: drawn ring [[lon, lat], ...] or MultiPolygon coords
    region_name: str | None = None    # set when the outline is an administrative boundary
    buffer_km: float | None = None    # border overlap used for that boundary
    region_osm: str | None = None     # its OSM id, e.g. R6267731 (Sintra-Cascais Natural Park)
    shapes: list | None = None        # drawn rectangles/polygons merged with the boundary: [{kind, ring}]


@dataclass
class Job:
    id: str
    params: JobParams
    status: str = "queued"            # queued | running | done | failed | cancelled
    stage: str = ""
    progress: float = 0.0
    created: float = field(default_factory=time.time)
    finished: float | None = None
    error: str | None = None
    files: list[dict] = field(default_factory=list)
    step: str = ""                    # download | crop | elevation | split | render (the UI's stage bar)
    steps: list[str] = field(default_factory=list)   # the steps reached so far, in order

    def __post_init__(self):
        self._log: deque[str] = deque(maxlen=600)
        self._proc: subprocess.Popen | None = None
        self._cancel = threading.Event()

    @property
    def dir(self) -> Path:
        return JOBS_DIR / self.id

    def log(self, msg: str):
        line = f"[{time.strftime('%H:%M:%S')}] {msg.rstrip()}"
        self._log.append(line)
        try:
            with open(self.dir / "build.log", "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def to_dict(self, with_log: bool = False) -> dict:
        d = asdict(self)
        d["area_km2"] = round(params_area_km2(self.params), 1)
        d["error"] = tidy_paths(d["error"])
        if with_log:
            d["log"] = [tidy_paths(line) for line in self._log]
        return d

    def save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "job.json").write_text(json.dumps(self.to_dict(), indent=2))

    def set_step(self, step: str):
        self.step = step
        if step not in self.steps:
            self.steps.append(step)

    def check_cancel(self):
        if self._cancel.is_set():
            raise Cancelled()

    def set_stage(self, stage: str, progress: float, step: str | None = None):
        self.stage, self.progress = stage, progress
        if step:
            self.set_step(step)
        self.log(f"== {stage}")
        self.save()


# --------------------------------------------------------------------------
# Manager: one worker thread, builds run sequentially
# --------------------------------------------------------------------------
class JobManager:
    def __init__(self):
        JOBS_DIR.mkdir(exist_ok=True)
        CACHE.mkdir(exist_ok=True)
        self.jobs: dict[str, Job] = {}
        self.queue: deque[str] = deque()
        self.cv = threading.Condition()
        self._load_existing()
        threading.Thread(target=self._worker, daemon=True).start()

    def _load_existing(self):
        for jf in sorted(JOBS_DIR.glob("*/job.json")):
            try:
                d = json.loads(jf.read_text())
                p = JobParams(**d.pop("params"))
                d.pop("area_km2", None)
                job = Job(params=p, **{k: v for k, v in d.items() if k in Job.__dataclass_fields__ and k != "params"})
                if job.status in ("queued", "running"):
                    job.status, job.error = "failed", "server restarted during build"
                logf = job.dir / "build.log"
                if logf.exists():
                    job._log.extend(logf.read_text(encoding="utf-8", errors="replace").splitlines()[-600:])
                self.jobs[job.id] = job
            except Exception as e:  # noqa: BLE001
                print(f"skip {jf}: {e}")

    def submit(self, params: JobParams) -> Job:
        if params.shapes:   # drawn shapes are merged with the boundary areas into one outline
            if not isinstance(params.shapes, list) or len(params.shapes) > 50:
                raise ValueError("at most 50 drawn shapes")
            params.polygon = merge_selection(params.polygon, params.shapes)
        if params.polygon:
            try:
                mp = [[[[float(x), float(y)] for x, y in ring] for ring in poly]
                      for poly in as_multipolygon(params.polygon)]
            except (TypeError, ValueError, IndexError):
                raise ValueError("invalid polygon") from None
            nverts = sum(len(r) for poly in mp for r in poly)
            if not mp or any(len(poly[0]) < 3 for poly in mp) or nverts > 20000:
                raise ValueError("polygon needs at least 3 corners (and at most 20000 in total)")
            # keep a drawn single ring in its simple form (the UI edits it)
            params.polygon = mp[0][0] if len(mp) == 1 and len(mp[0]) == 1 else mp
            xs = [x for poly in mp for x, _ in poly[0]]
            ys = [y for poly in mp for _, y in poly[0]]
            params.bbox = [min(xs), min(ys), max(xs), max(ys)]
        else:
            params.polygon = params.region_name = params.buffer_km = params.region_osm = None
        # Russia and Belarus are disabled (war against Ukraine): refuse areas inside them, cut them out of others
        import blocked
        from shapely.geometry import MultiPolygon, Polygon
        if params.polygon:
            g = MultiPolygon([Polygon(p[0], p[1:]) for p in as_multipolygon(params.polygon)])
        else:
            g = blocked.bbox_polygon(*params.bbox)
        if blocked.check(g)["blocked"]:
            raise blocked.BlockedArea()
        if blocked.touches(g):
            rest = blocked.remove_from(g)          # BlockedArea when (almost) all of it is there
            params.polygon = blocked.to_coords(rest)
            xs = [x for poly in params.polygon for x, _ in poly[0]]
            ys = [y for poly in params.polygon for _, y in poly[0]]
            params.bbox = [min(xs), min(ys), max(xs), max(ys)]
            clipped_note = "the part in Russia/Belarus was removed (disabled because of the war against Ukraine)"
        else:
            clipped_note = ""
        w, s, e, n = params.bbox
        if not (-180 <= w < e <= 180 and -85 <= s < n <= 85):
            raise ValueError("invalid bounding box")
        area = params_area_km2(params)
        if area > HARD_MAX_KM2:
            raise ValueError(f"area too large ({area:,.0f} km², max {HARD_MAX_KM2:,} km²)")
        params.contour_step = int(params.contour_step)
        if params.contour_step not in (5, 10, 20, 25, 50, 100):
            raise ValueError("contour step must be one of 5, 10, 20, 25, 50, 100")
        params.name = (params.name or "OSM Mapy").strip()[:40]
        if not params.family_id:
            params.family_id = auto_family_id(params.name)
        if not (1 <= int(params.family_id) <= 65535):
            raise ValueError("family id must be 1..65535")
        params.family_id = int(params.family_id)
        params.pois = [k for k in (params.pois or []) if k in POI_CATEGORIES]
        job = Job(id=time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4], params=params)
        job.save()
        drawn = f" + {len(params.shapes)} drawn shape(s)" if params.shapes and params.region_name else ""
        shape = ("bbox" if not params.polygon else
                 f"region '{params.region_name}' +{params.buffer_km or 0:g} km{drawn}" if params.region_name else
                 f"polygon ({sum(len(r) for poly in as_multipolygon(params.polygon) for r in poly)} corners)")
        job.log(f"queued: {shape} bbox={params.bbox} area={area:,.0f} km² family id={params.family_id}")
        if clipped_note:
            job.log(f"note: {clipped_note}")
        with self.cv:
            self.jobs[job.id] = job
            self.queue.append(job.id)
            self.cv.notify()
        return job

    def cancel(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if not job or job.status not in ("queued", "running"):
            return False
        job._cancel.set()
        with self.cv:
            if job_id in self.queue:
                self.queue.remove(job_id)
                job.status = "cancelled"
                job.save()
        if job._proc and job._proc.poll() is None:
            try:
                os.killpg(job._proc.pid, signal.SIGTERM)
            except OSError:
                job._proc.terminate()
        return True

    def restart(self, job_id: str) -> bool:
        """Run a finished, failed or cancelled build again with the same settings, in place."""
        job = self.jobs.get(job_id)
        if not job or job.status in ("queued", "running"):
            return False
        for f in job.files:                                   # the old map files
            (job.dir / f["name"]).unlink(missing_ok=True)
        shutil.rmtree(job.dir / "map", ignore_errors=True)   # work/ stays: finished steps are reused
        job.status, job.stage, job.progress = "queued", "", 0.0
        job.step, job.steps = "", []
        job.error = job.finished = None
        job.files = []
        job._cancel = threading.Event()
        job._proc = None
        job.log("---- restarted ----")
        if job.params.unicode and job.params.family_id == 4321:
            # made with the old defaults (Unicode labels, family ID 4321), which an Edge MTB does not show
            job.params.unicode = False
            job.params.family_id = auto_family_id(job.params.name)
            job.log(f"old defaults replaced: labels in a code page, family id={job.params.family_id}")
        job.save()
        with self.cv:
            self.queue.append(job.id)
            self.cv.notify()
        return True

    def delete(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if not job or job.status in ("queued", "running"):
            return False
        shutil.rmtree(job.dir, ignore_errors=True)
        del self.jobs[job_id]
        return True

    def _worker(self):
        while True:
            with self.cv:
                while not self.queue:
                    self.cv.wait()
                job = self.jobs[self.queue.popleft()]
            job.status = "running"
            job.save()
            try:
                build(job)
                job.status, job.progress, job.stage = "done", 1.0, "finished"
                job.log("Build finished.")
            except Cancelled:
                job.status, job.error = "cancelled", "cancelled by user"
                job.log("Cancelled.")
            except Exception as e:  # noqa: BLE001
                job.status, job.error = "failed", str(e)
                job.log(f"ERROR: {e}")
            job.finished = time.time()
            job.save()


# --------------------------------------------------------------------------
# Pipeline steps
# --------------------------------------------------------------------------
def run(job: Job, cmd: list[str], cwd: Path | None = None, progress_cb=None):
    job.log("$ " + " ".join(cmd))
    job.check_cancel()
    proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, bufsize=1, start_new_session=True,
                            env={**os.environ, "PYTHONUNBUFFERED": "1"})
    job._proc = proc
    assert proc.stdout
    for line in proc.stdout:
        line = line.rstrip()
        if line:
            job.log("  " + line)
            if progress_cb:
                progress_cb(line)
    rc = proc.wait()
    job._proc = None
    job.check_cancel()
    if rc != 0:
        tool = next((Path(c).stem for c in cmd if c.endswith(".jar")), Path(cmd[0]).name)
        raise RuntimeError(f"{tool} failed (exit {rc}); see log")


def http_download(job: Job, url: str, dest: Path, data: bytes | None = None, stage_from=0.0, stage_to=0.0,
                  expected: int | None = None, timeout: int = 1200, user_agent: str = USER_AGENT):
    if blocked_host(url):
        raise RuntimeError(f"refusing to download from {urllib.parse.urlsplit(url).hostname}")
    req = urllib.request.Request(url, data=data, headers={"User-Agent": user_agent})
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0) or expected
        got, last = 0, 0.0
        while True:
            job.check_cancel()
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if time.time() - last > 2:
                last = time.time()
                if total:
                    job.progress = stage_from + (stage_to - stage_from) * min(1, got / total)
                job.stage = f"{job.stage.split(' (')[0]} ({got / 1e6:.1f} MB)"
    tmp.rename(dest)
    job.log(f"downloaded {dest.name}: {dest.stat().st_size / 1e6:.1f} MB")


def fetch_overpass(job: Job, dest: Path):
    w, s, e, n = job.params.bbox
    b = f"{s},{w},{n},{e}"
    # Equivalent of the OSM API "map" call: everything in the box, complete
    # ways, and the relations that reference them (multipolygons, routes, ...).
    query = f"""[out:xml][timeout:900][maxsize:4000000000];
way({b})->.w;
(node({b}); node(w.w);)->.n;
(rel(bn.n); rel(bw.w);)->.r;
(.n; .w; .r;);
out;"""
    data = urllib.parse.urlencode({"data": query}).encode()
    last_err = None
    for ep in OVERPASS_ENDPOINTS:
        try:  # quick health probe so unreachable mirrors are skipped fast
            urllib.request.urlopen(urllib.request.Request(
                ep.replace("/interpreter", "/status"), headers={"User-Agent": OVERPASS_UA}), timeout=15).read(200)
        except Exception as ex:  # noqa: BLE001
            job.log(f"Overpass {ep} unavailable ({ex}), trying next")
            last_err = ex
            continue
        for attempt in range(2):
            job.check_cancel()
            try:
                job.log(f"Overpass: {ep}")
                http_download(job, ep, dest, data=data, stage_from=0.02, stage_to=0.25, user_agent=OVERPASS_UA)
                head = dest.read_bytes()[:2000]
                if b"<osm" not in head:
                    raise RuntimeError("unexpected response: " + head[:300].decode(errors="replace"))
                tail = dest.read_bytes()[-3000:]
                if b"runtime error" in tail or b"remark" in tail and b"error" in tail:
                    raise RuntimeError("Overpass reported an error (area too large or server busy)")
                return
            except Cancelled:
                raise
            except Exception as ex:  # noqa: BLE001
                last_err = ex
                job.log(f"  failed: {ex}")
                time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"all Overpass servers failed: {last_err}")


def _point_in_poly(x: float, y: float, ring: list) -> bool:
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi + 1e-15) + xi:
            inside = not inside
        j = i
    return inside


def _geom_contains(geom: dict, pts: list[tuple[float, float]]) -> bool:
    polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
    for x, y in pts:
        if not any(_point_in_poly(x, y, p[0]) and not any(_point_in_poly(x, y, h) for h in p[1:]) for p in polys):
            return False
    return True


def _cover_points(params) -> list[tuple[float, float]]:
    """Points that must each lie in a chosen extract: the outline's corners plus a grid inside the
    selection, so a region lying wholly inside a large outline or rectangle is not missed."""
    w, s, e, n = params.bbox
    grid = [(w + (e - w) * i / 7, s + (n - s) * j / 7) for i in range(8) for j in range(8)]
    if not params.polygon:
        return grid
    from shapely.geometry import MultiPolygon, Point, Polygon
    from shapely.prepared import prep
    shape = prep(MultiPolygon([Polygon(p[0], p[1:]) for p in as_multipolygon(params.polygon)]).buffer(0))
    return poly_sample_points(params.polygon) + [pt for pt in grid if shape.contains(Point(pt))]


def pick_geofabrik_regions(job: Job) -> list[dict]:
    """Smallest Geofabrik extracts that together cover the selection.

    Several regional files are much cheaper than one covering them all: an area across the
    Portugal-Spain border needs Portugal and Galicia, not the 30 GB Europe file. Continent-sized
    extracts are never used; points only they cover (open sea) are skipped."""
    idx = CACHE / "geofabrik-index.json"
    if not idx.exists() or time.time() - idx.stat().st_mtime > 7 * 86400:
        job.log("downloading Geofabrik index")
        http_download(job, GEOFABRIK_INDEX, idx)
    feats = []
    for f in json.loads(idx.read_text())["features"]:
        g, p = f.get("geometry"), f["properties"]
        if not g or "pbf" not in p.get("urls", {}) or not p.get("parent"):
            continue
        polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
        xs = [c[0] for poly in polys for c in poly[0]]
        ys = [c[1] for poly in polys for c in poly[0]]
        feats.append(((max(xs) - min(xs)) * (max(ys) - min(ys)), (min(xs), min(ys), max(xs), max(ys)), g, p))
    feats.sort(key=lambda t: t[0])
    chosen: dict[str, dict] = {}
    for x, y in _cover_points(job.params):
        if any(_geom_contains(c["_geom"], [(x, y)]) for c in chosen.values()):
            continue
        for _, (w, s, e, n), g, p in feats:     # smallest first
            if w <= x <= e and s <= y <= n and _geom_contains(g, [(x, y)]):
                chosen[p["id"]] = {**p, "_geom": g}
                break
    if not chosen:
        raise RuntimeError("no Geofabrik extract covers this area")
    return list(chosen.values())


def fetch_geofabrik(job: Job, dest: Path):
    osmium = which("osmium")
    if not osmium:
        raise RuntimeError("osmium-tool is required for large areas: brew install osmium-tool")
    regions = pick_geofabrik_regions(job)
    job.log("Geofabrik extract(s): " + ", ".join(r["name"] for r in regions))
    gdir = CACHE / "geofabrik"
    gdir.mkdir(exist_ok=True)
    w, s, e, n = job.params.bbox
    poly = job.dir / "work" / "area.poly"
    clip = ["-p", str(poly)] if job.params.polygon and poly.exists() else ["-b", f"{w},{s},{e},{n}"]
    parts = []
    for i, region in enumerate(regions):
        pbf = gdir / f"{region['id'].replace('/', '_')}-latest.osm.pbf"
        if not pbf.exists() or time.time() - pbf.stat().st_mtime > 7 * 86400:
            job.stage = f"Downloading {region['name']} extract"
            job.set_step("download")
            f0 = 0.02 + 0.2 * i / len(regions)
            http_download(job, region["urls"]["pbf"], pbf, stage_from=f0, stage_to=f0 + 0.2 / len(regions),
                          timeout=3600)
        else:
            job.log(f"using cached {pbf.name}")
        job.set_stage(f"Cropping {region['name']} extract to selection", 0.23, "crop")
        out = dest if len(regions) == 1 else dest.with_name(f"part{i}.osm.pbf")
        run(job, [osmium, "extract", *clip, "--strategy=smart", "--overwrite", "-o", str(out), str(pbf)])
        parts.append(out)
    if len(parts) > 1:
        job.set_stage("Merging extracts", 0.25, "crop")
        merged = dest.with_name("merged.osm.pbf")
        run(job, [osmium, "merge", "--overwrite", "-o", str(merged), *map(str, parts)])
        for p_ in parts:
            p_.unlink(missing_ok=True)
        # extracts downloaded on different days can hold two versions of an object near their
        # shared border, which splitter rejects ("IDs are not sorted"): keep the newest of each
        run(job, [osmium, "time-filter", "--overwrite", "-o", str(dest), str(merged)])
        merged.unlink(missing_ok=True)


def make_contours(job: Job, work: Path) -> tuple[list[Path], Path]:
    cmd = pyhgtmap_cmd()
    if not cmd:
        raise RuntimeError("pyhgtmap not installed - run scripts/setup.sh")
    hgt = CACHE / "hgt"
    hgt.mkdir(exist_ok=True)
    w, s, e, n = job.params.bbox
    step = job.params.contour_step
    major, medium = (step * 10, step * 5) if step >= 10 else (100, 50)
    out_prefix = work / "contours"
    osmium = which("osmium")
    for old in work.glob("contours*.osm.pbf"):     # left by a run that stopped half-way
        old.unlink()
    run(job, cmd + [
        *([f"--polygon={work / 'area.poly'}"] if job.params.polygon
          else [f"--area={w:.6f}:{s:.6f}:{e:.6f}:{n:.6f}"]),
        f"--step={step}", f"--line-cat={major},{medium}",
        "--sources=view1,view3",       # srtm3 needs an Earthdata login; tiles with no file (open sea) are skipped
        f"--hgtdir={hgt}", "--pbf", "--no-zero-contour",
        "--simplifyContoursEpsilon=0.00005",
        "--start-node-id=20000000000", "--start-way-id=20000000000",
        # tiled output lets pyhgtmap use every core; without osmium to merge the tiles, one file
        *([f"--jobs={CPUS}"] if osmium else ["--max-nodes-per-tile=0"]), f"--output-prefix={out_prefix}",
    ], cwd=work)
    files = sorted(work.glob("contours_*.osm.pbf"))
    if not files:
        raise RuntimeError("pyhgtmap produced no contour file")
    if len(files) > 1:
        # parallel jobs number the tiles in the order they finish, but splitter reads its inputs
        # as one stream and needs IDs that only go up: merge them into one sorted file
        merged = work / "contours.osm.pbf"
        run(job, [osmium, "merge", "--overwrite", "-o", str(merged), *map(str, files)])
        for f in files:
            f.unlink(missing_ok=True)
        files = [merged]
    return files, hgt


def find_hgt_dirs(hgt_root: Path) -> list[str]:
    dirs = sorted({str(p.parent) for p in hgt_root.rglob("*.hgt")} |
                  {str(p.parent) for p in hgt_root.rglob("*.hgt.zip")})
    # 1" data first so mkgmap prefers it
    return sorted(dirs, key=lambda d: (("1" not in Path(d).name), d))


# Bump a step's number when its output changes, so builds restarted after an update redo it.
STEP_VERSIONS = {"data": 2, "elevation": 2, "split": 2}


class Checkpoints:
    """Steps a build has finished, kept in work/checkpoints.json so Restart can skip them.

    Each entry holds a key made from the settings the step used and the files it produced. A step is
    reused only if its key matches, all its files are still there and no earlier step had to run again.
    """

    def __init__(self, work: Path):
        self.work, self.path = work, work / "checkpoints.json"
        try:
            self.steps = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.steps = {}
        self.fresh = False                  # set once a step runs: every later step runs too

    @staticmethod
    def key(step: str, *parts) -> str:
        return json.dumps([STEP_VERSIONS[step], *parts], sort_keys=True, separators=(",", ":"))

    def reuse(self, step: str, key: str) -> list[Path] | None:
        e = self.steps.get(step)
        if self.fresh or not e or e.get("key") != key:
            return None
        files = [self.work / f for f in e["files"]]
        return files if files and all(f.exists() for f in files) else None

    def start(self, step: str):
        """The step runs now: forget it (and so everything after it) until it finishes."""
        self.fresh = True
        if self.steps.pop(step, None) is not None:
            self._save()

    def done(self, step: str, key: str, files: list[Path]):
        self.steps[step] = {"key": key, "files": [str(f.relative_to(self.work)) for f in files]}
        self._save()

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.steps, indent=1))
        tmp.replace(self.path)


def build(job: Job):
    p = job.params
    work = job.dir / "work"
    out = job.dir / "map"
    if not (work / "checkpoints.json").exists():
        shutil.rmtree(work, ignore_errors=True)     # left by an older version: nothing to reuse
    shutil.rmtree(out, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True)
    cp = Checkpoints(work)
    java = which("java")
    if not java or not MKGMAP.exists() or not SPLITTER.exists():
        raise RuntimeError("java/mkgmap/splitter missing - run scripts/setup.sh")

    w, s, e, n = p.bbox
    area = params_area_km2(p)
    poly = work / "area.poly"
    if p.polygon:
        write_poly(p.polygon, poly)                                    # osmium, pyhgtmap: exact
        java_poly = write_java_poly(java, p.polygon, work / "area-java.poly", job)   # splitter, mkgmap
    source = p.source
    if source == "auto":
        source = "overpass" if area <= OVERPASS_MAX_KM2 or not which("osmium") else "geofabrik"

    # 1. OSM data
    data_key = cp.key("data", p.bbox, p.polygon, p.source)
    reused = cp.reuse("data", data_key)
    if reused:
        osm = reused[0]
        job.set_stage("Reusing OSM data from the previous run", 0.26, "crop")
    else:
        cp.start("data")
        osm = fetch_data(job, work, poly, source)
        cp.done("data", data_key, [osm])
    inputs = [osm]
    marks = work / "marks.osm"
    if not (reused and marks.exists()):
        try:
            marks = make_marks(job, work, osm)
        except Cancelled:
            raise
        except Exception as ex:  # noqa: BLE001
            job.log(f"WARNING: trail plates skipped: {ex}")
            marks = None
    if marks:
        inputs.append(marks)

    # 2. contours + DEM
    hgt_root = None
    elev_key = cp.key("elevation", p.bbox, p.polygon, p.contour_step)
    if p.contours or p.hillshade:
        reused = cp.reuse("elevation", elev_key)
        if reused:
            job.set_stage("Reusing contour lines from the previous run", 0.44, "elevation")
            hgt_root = CACHE / "hgt"
            if p.contours:
                inputs += reused
        else:
            job.set_stage("Elevation data & contour lines", 0.3, "elevation")
            cp.start("elevation")
            try:
                cfiles, hgt_root = make_contours(job, work)
                cp.done("elevation", elev_key, cfiles)
                if p.contours:
                    inputs += cfiles
            except Cancelled:
                raise
            except Exception as ex:  # noqa: BLE001
                job.log(f"WARNING: contour generation failed, continuing without: {ex}")

    # 3. split
    split = work / "split"
    mapid = p.family_id * 1000 + 1 if p.family_id < 99999 else 63240001
    split_key = cp.key("split", data_key, elev_key if p.contours else None, mapid, p.polygon)
    if cp.reuse("split", split_key):
        job.set_stage("Reusing Garmin tiles from the previous run", 0.55, "split")
    else:
        job.set_stage("Splitting into Garmin tiles", 0.45, "split")
        cp.start("split")
        shutil.rmtree(split, ignore_errors=True)
        split.mkdir()
        run(job, [java, f"-Xmx{JAVA_MEM}", "-jar", str(SPLITTER),
                  f"--output-dir={split}", f"--mapid={mapid}", "--max-nodes=1600000",
                  f"--max-threads={CPUS}", "--output=pbf"]
            + ([f"--polygon-file={java_poly}"] if p.polygon else [])
            + [str(i) for i in inputs])
        cp.done("split", split_key, sorted(f for f in split.iterdir() if f.is_file()))

    # 4. mkgmap
    render(job, p, java, java_poly if p.polygon else None, split, out, hgt_root)


# --------------------------------------------------------------------------
# Trail marks: plates with the route number and Camino shells, placed along the routes as points
# (a Garmin draws line labels along the line, too small to read on an Edge)
# --------------------------------------------------------------------------
CAMINO_NAME = (r"(?i)(santiago|compostela|xacobeo|jacques|jakob|jakub|jacob|camino portugu|caminho portugu|cami.o portugu"
               r"|camino del norte|camino primitivo|camino franc|camino ingl|via de la plata)")
MARK_KINDS = ("red", "blue", "green", "yellow", "other", "cycle", "shell")      # mapy:mark=<kind>, see points
MARK_EVERY = {"shell": 1500}        # m between marks of one route
MARK_EVERY_DEFAULT = 2500
MARK_GAP_SAME = 1200                # m: no mark this close to one of the same kind and number (overlapping routes)
MARK_GAP_ANY = 250                  # m: nor this close to any other mark, so they don't pile up
MARK_ID = 1 << 42                   # node ids for the marks, far above OSM's


def is_camino(tags: dict) -> bool:
    """A Way of St James route (mirrors the rule in style/mapy/relations)."""
    g = tags.get
    return g("type") == "route" and g("route") in ("hiking", "foot", "walking") and g("state") != "proposed" \
        and g("pilgrimage") != "no" and bool(
            g("pilgrimage") or "shell" in g("osmc:symbol", "") or re.search(CAMINO_NAME, g("name", "")))


def trail_mark(tags: dict) -> tuple[str, str] | None:
    """(kind, route number) of the plate for a route relation, or None for no plates."""
    g = tags.get
    if g("type") != "route" or g("state") == "proposed":
        return None
    if is_camino(tags):
        return "shell", ""
    if g("route") in ("bicycle", "mtb"):
        return ("cycle", g("ref")) if g("ref") else None
    if g("route") not in ("hiking", "foot", "walking"):
        return None
    osmc = g("osmc:symbol", "")
    parts = osmc.split(":")
    stripe = parts[2].split("_")[0] if len(parts) > 2 else ""
    col = next((c for c in (stripe, parts[0], g("colour", "")) if c in MARK_KINDS[:4]), "other")
    if col == "other" and not g("ref"):
        return None
    return col, g("ref", "")


def _metres(a, b) -> float:
    kx = 111320 * math.cos(math.radians((a[1] + b[1]) / 2))
    return math.hypot((b[0] - a[0]) * kx, (b[1] - a[1]) * 110540)


def place_marks(routes: list[tuple[tuple[str, str], list[list]]], taken: list | None = None) -> list[tuple]:
    """Marks along routes, each ((kind, ref), [lines walked in order]): one every MARK_EVERY m of a route,
    skipping spots near a mark of the same kind and number or right next to any other.
    Returns [((kind, ref), (lon, lat))]."""
    taken = [] if taken is None else taken          # [((kind, ref), point)]
    new = []
    for key, lines in routes:
        every = MARK_EVERY.get(key[0], MARK_EVERY_DEFAULT)
        to_next = every / 2
        for line in lines:
            for a, b in zip(line, line[1:]):
                d = _metres(a, b)
                pos = 0.0
                while d - pos >= to_next:
                    pos += to_next
                    f = pos / d
                    pt = (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)
                    if any(k == key and _metres(pt, q) < MARK_GAP_SAME for k, q in taken):
                        to_next = every                         # this route already has a plate here
                    elif any(_metres(pt, q) < MARK_GAP_ANY for _, q in taken):
                        to_next = MARK_GAP_ANY                  # another trail's plate: a bit further on
                    else:
                        taken.append((key, pt))
                        new.append((key, pt))
                        to_next = every
                to_next -= d - pos
    return new


def make_marks(job: Job, work: Path, osm: Path) -> Path | None:
    """An OSM file of trail-mark points (plates and Camino shells), or None if there are none."""
    from preview import _opl_tags       # preview imports this module
    from xml.sax.saxutils import quoteattr
    osmium = which("osmium")
    out = work / "marks.osm"
    out.unlink(missing_ok=True)
    if not osmium:
        return None
    rel = work / "routes.osm.pbf"
    run(job, [osmium, "tags-filter", "--overwrite", "-o", str(rel), str(osm),
              "r/route=hiking,foot,walking,bicycle,mtb"])
    opl = subprocess.run([osmium, "cat", "-t", "relation", "-f", "opl", str(rel)],
                         capture_output=True, text=True, check=True).stdout
    routes = []
    for line in opl.splitlines():
        parts = {p[0]: p[1:] for p in line.split(" ") if p}
        mark = trail_mark(_opl_tags(parts.get("T", "")))
        if mark:
            routes.append((mark, [int(m[1:].split("@")[0]) for m in parts.get("M", "").split(",") if m.startswith("w")]))
    if not routes:
        rel.unlink(missing_ok=True)
        return None
    geo = subprocess.run([osmium, "export", "-f", "geojsonseq", "-u", "type_id", "--geometry-types=linestring",
                          str(rel)], capture_output=True, text=True, check=True).stdout
    ways = {}
    for line in geo.split("\n"):              # not splitlines(): it also splits at the \x1e record marks
        line = line.strip("\x1e \r")
        if not line:
            continue
        f = json.loads(line)
        if str(f.get("id", "")).startswith("w"):
            ways[int(f["id"][1:])] = f["geometry"]["coordinates"]
    rel.unlink(missing_ok=True)
    # shells first, then the routes with the most marks to place, so long trails get evenly spaced plates
    routes.sort(key=lambda r: (r[0][0] != "shell", -len(r[1])))
    marks = place_marks([(mark, [ways[w] for w in members if w in ways]) for mark, members in routes])
    if not marks:
        return None
    with out.open("w") as fh:
        fh.write("<?xml version='1.0' encoding='UTF-8'?>\n<osm version=\"0.6\" generator=\"garmin-map-builder\">\n")
        for i, ((kind, ref), (lon, lat)) in enumerate(marks):
            name = f'<tag k="name" v={quoteattr(ref)}/>' if ref else ""
            fh.write(f' <node id="{MARK_ID + i}" version="1" lat="{lat:.7f}" lon="{lon:.7f}">'
                     f'<tag k="mapy:mark" v="{kind}"/>{name}</node>\n')
        fh.write("</osm>\n")
    job.log(f"{len(marks)} trail plates and Camino shells")
    return out


def fetch_data(job: Job, work: Path, poly: Path, source: str) -> Path:
    """Download the OSM data for the selection, cut to the outline. Returns the file."""
    p = job.params
    if source == "geofabrik":
        job.set_stage("Downloading OSM data (Geofabrik)", 0.02, "download")
        osm = work / "data.osm.pbf"
        fetch_geofabrik(job, osm)
    else:
        job.set_stage("Downloading OSM data (Overpass)", 0.02, "download")
        osm = work / "data.osm"
        try:
            fetch_overpass(job, osm)
        except Cancelled:
            raise
        except Exception as ex:  # noqa: BLE001
            if p.source != "auto" or not which("osmium"):
                raise
            job.log(f"Overpass failed ({ex}); falling back to a Geofabrik extract")
            job.set_stage("Downloading OSM data (Geofabrik)", 0.02, "download")
            osm = work / "data.osm.pbf"
            fetch_geofabrik(job, osm)
    if p.polygon and osm.suffix == ".osm":
        # Overpass returned the polygon's bounding box: cut it down to the outline
        if which("osmium"):
            job.set_stage("Clipping data to polygon", 0.26, "crop")
            clipped = work / "data-clipped.osm.pbf"
            run(job, [which("osmium"), "extract", "-p", str(poly), "--strategy=smart", "--overwrite",
                      "-o", str(clipped), str(osm)])
            osm = clipped
        else:
            job.log("WARNING: osmium not installed - map covers the polygon's bounding box")
    return osm


def render(job: Job, p: JobParams, java: str, java_poly: Path | None, split: Path, out: Path,
           hgt_root: Path | None):
    work = split.parent
    job.set_stage("Compiling Garmin map (mkgmap)", 0.55, "render")
    tiles = len(list(split.glob("*.osm.pbf")))
    done_tiles = [0]

    def on_line(line: str):
        if "Finished" in line or "finished" in line or line.startswith("Time"):
            pass
        if ".osm.pbf" in line and ("Processing" in line or "Started" in line or "MapMaker" in line):
            done_tiles[0] += 1
            job.progress = 0.55 + 0.4 * min(1, done_tiles[0] / max(1, tiles))

    name = p.name
    # data/translit comes first on the classpath, so its letter tables replace the ones in mkgmap.jar
    args = [java, f"-Xmx{JAVA_MEM}", "-cp", f"{TRANSLIT}{os.pathsep}{MKGMAP}", "uk.me.parabola.mkgmap.main.Main",
            f"--output-dir={out}",
            f"--style-file={STYLE_DIR}", "--style=mapy",
            f"--family-id={p.family_id}", "--product-id=1",
            f"--family-name={name}", f"--series-name={name}", f"--area-name={name}",
            f"--description={name}", "--country-name=OSM",
            "--copyright-message=Map data (c) OpenStreetMap contributors, ODbL",
            f"--max-jobs={CPUS}",
            "--lower-case",
            # The Edge MTB hides Unicode (65001) maps and shows every letter of a 1250 map as a ?;
            # 1252 works, and mkgmap writes letters it lacks without accents (ř -> r)
            "--code-page=65001" if p.unicode else "--code-page=1252",
            "--add-pois-to-areas", "--link-pois-to-ways", "--add-pois-to-lines",
            "--process-destination", "--process-exits",
            "--location-autofill=is_in,nearest",
            "--generate-sea=multipolygon,extend-sea-sectors,close-gaps=6000,floodblocker",
            "--name-tag-list=name,name:en,int_name",
            "--min-size-polygon=8", "--polygon-size-limits=24:12,22:16,21:20,20:24,18:28,16:32",  # fewer small areas when zoomed out
            "--reduce-point-density=3.4", "--reduce-point-density-polygon=6",
            "--make-opposite-cycleways",
            "--drive-on=detect,right",
            "--show-profiles=1",
            "--gmapsupp", "--tdbfile", "--index",
            ]
    args.append("--style-option=" + ";".join([f"poi_{k}={int(k in p.pois)}" for k in POI_CATEGORIES]
                                             + [f"latin={int(not p.unicode)}"]))
    if p.routing:
        args += ["--route", "--housenumbers"]
    if p.hillshade and hgt_root and find_hgt_dirs(hgt_root):
        args += [f"--dem={','.join(find_hgt_dirs(hgt_root))}",
                 "--dem-dists=3312,6624,13248,26512,53024,106048", "--dem-interpolation=bicubic",
                 "--overview-dem-dist=88320"]
        if java_poly:
            args.append(f"--dem-poly={java_poly}")
    args += ["-c", str(split / "template.args"), str(TYP_TXT)]
    run(job, args, progress_cb=on_line)

    img = out / "gmapsupp.img"
    if not img.exists():
        raise RuntimeError("mkgmap did not produce gmapsupp.img")
    # friendly filename on download
    final = job.dir / f"{safe_name(name)}-gmapsupp.img"
    shutil.copy2(img, final)
    job.files = [{"name": final.name, "size": final.stat().st_size, "kind": "gmapsupp"}]
    typ = next(out.glob("*.typ"), None)
    if typ:
        t = job.dir / f"{safe_name(name)}.typ"
        shutil.copy2(typ, t)
        job.files.append({"name": t.name, "size": t.stat().st_size, "kind": "typ"})
    shutil.rmtree(work, ignore_errors=True)  # keep disk usage down; the map dir stays
    job.log(f"gmapsupp.img: {final.stat().st_size / 1e6:.1f} MB")


def safe_name(s: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in s).strip("_") or "map"
