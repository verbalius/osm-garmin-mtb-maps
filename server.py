#!/usr/bin/env python3
"""Local web UI for building Mapy.cz-styled Garmin maps from OpenStreetMap.

    uv run python server.py            # then open http://localhost:8765
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

import builder
import preview
import blocked
import region
from builder import JobManager, JobParams, tool_status

WEB = Path(__file__).resolve().parent / "web"
manager: JobManager


class Handler(BaseHTTPRequestHandler):
    server_version = "custom-garmin-maps/0.1"

    def log_message(self, fmt, *args):  # quieter console: skip polling noise
        first = str(args[0]) if args else ""
        if any(x in first for x in ("/api/jobs", "/api/preview")) and '" 200' in fmt % args:
            return
        super().log_message(fmt, *args)

    # ---- helpers
    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: Path, download_name: str | None = None):
        if not path.is_file():
            return self._json({"error": "not found"}, 404)
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        size = path.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        if download_name:
            self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
        self.end_headers()
        with open(path, "rb") as f:
            while chunk := f.read(1 << 20):
                self.wfile.write(chunk)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    # ---- routes
    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        parts = [p for p in path.split("/") if p]
        if path in ("/", "/index.html"):
            return self._file(WEB / "index.html")
        if parts[:1] == ["static"] and len(parts) == 2:
            return self._file(WEB / Path(parts[1]).name)
        if path in ("/api/region/at", "/api/region/neighbours"):
            from urllib.parse import parse_qs
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            try:
                if path.endswith("/at"):
                    return self._json(region.at_point(float(q["lat"]), float(q["lon"]), q.get("level", "country")))
                return self._json(region.neighbours(q.get("osm", ""), int(q.get("zoom", 3))))
            except blocked.BlockedArea as e:
                return self._json({"error": str(e), "blocked": True}, 451)
            except (ValueError, KeyError) as e:
                return self._json({"error": str(e)}, 400)
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                return self._json({"error": builder.tidy_paths(str(e)) or type(e).__name__}, 502)
        if path == "/api/region":
            from urllib.parse import parse_qs
            q = parse_qs(urlparse(self.path).query)
            try:
                return self._json(region.region(q.get("osm", [""])[0], float(q.get("buffer", ["0"])[0]),
                                                islands=q.get("islands", ["0"])[0] == "1"))
            except blocked.BlockedArea as e:
                return self._json({"error": str(e), "blocked": True}, 451)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                return self._json({"error": builder.tidy_paths(str(e)) or type(e).__name__}, 502)
        if path == "/api/preview/style":
            return self._json(preview.style())
        if path == "/api/preview/cell":
            from urllib.parse import parse_qs
            q = parse_qs(urlparse(self.path).query)
            try:
                data = preview.cell(int(q["x"][0]), int(q["y"][0]))
            except blocked.BlockedArea as e:
                return self._json({"error": str(e), "blocked": True}, 451)
            except Exception as e:  # noqa: BLE001
                import traceback
                print(f"[preview] cell {q.get('x')},{q.get('y')} failed:")
                traceback.print_exc()
                return self._json({"error": builder.tidy_paths(str(e)) or type(e).__name__}, 500)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return None
        if path == "/api/status":
            return self._json(tool_status())
        if path == "/api/jobs":
            jobs = sorted(manager.jobs.values(), key=lambda j: j.created, reverse=True)
            return self._json([j.to_dict() for j in jobs])
        if parts[:2] == ["api", "jobs"] and len(parts) == 3:
            job = manager.jobs.get(parts[2])
            return self._json(job.to_dict(with_log=True)) if job else self._json({"error": "not found"}, 404)
        if parts[:2] == ["api", "jobs"] and len(parts) == 5 and parts[3] == "files":
            job = manager.jobs.get(parts[2])
            names = {f["name"] for f in (job.files if job else [])}
            if not job or parts[4] not in names:
                return self._json({"error": "not found"}, 404)
            return self._file(job.dir / parts[4], download_name=parts[4])
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        parts = [p for p in urlparse(self.path).path.split("/") if p]
        try:
            if parts == ["api", "area-check"]:
                d = self._body()
                merged = builder.merge_selection(d.get("polygon"), d.get("shapes"))
                if not merged:
                    return self._json({"blocked": False, "clipped": False, "area_km2": 0})
                out = blocked.check(blocked.area_of(None, merged))
                out["area_km2"] = round(builder.polygon_area_km2(merged), 1)
                out["outline"] = merged            # the map shows overlapping pieces as one outline
                out["merge"] = builder.overlapping_shapes(d.get("shapes"))   # overlapping drawn shapes become one
                return self._json(out)
            if parts == ["api", "jobs"]:
                d = self._body()
                allowed = JobParams.__dataclass_fields__.keys()
                params = JobParams(**{k: v for k, v in d.items() if k in allowed})
                params.bbox = [float(x) for x in params.bbox]
                return self._json(manager.submit(params).to_dict(), 201)
            if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "cancel":
                return self._json({"ok": manager.cancel(parts[2])})
            if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "restart":
                ok = manager.restart(parts[2])
                return self._json({"ok": ok} if ok else {"error": "this build can't be restarted now"}, 200 if ok else 409)
        except blocked.BlockedArea as e:
            return self._json({"error": str(e), "blocked": True}, 451)
        except (ValueError, TypeError) as e:
            return self._json({"error": str(e)}, 400)
        return self._json({"error": "not found"}, 404)

    def do_DELETE(self):
        parts = [p for p in urlparse(self.path).path.split("/") if p]
        if len(parts) == 3 and parts[:2] == ["api", "jobs"]:
            return self._json({"ok": manager.delete(parts[2])})
        return self._json({"error": "not found"}, 404)


def main():
    global manager
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--open", action="store_true", help="open the browser")
    a = ap.parse_args()
    manager = JobManager()
    try:
        srv = ThreadingHTTPServer((a.host, a.port), Handler)
    except OSError as e:
        if e.errno in (48, 98):  # EADDRINUSE (macOS, Linux)
            raise SystemExit(f"Port {a.port} is already in use - is the server already running? "
                             f"Open http://localhost:{a.port} or start with --port {a.port + 1}")
        raise
    url = f"http://{'localhost' if a.host in ('127.0.0.1', '0.0.0.0') else a.host}:{a.port}"
    print(f"Garmin map builder running at {url}  (Ctrl+C to stop)")
    if a.open:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
