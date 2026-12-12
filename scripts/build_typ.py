#!/usr/bin/env python3
"""Generate style/mapy-typ.txt: a Mapy.cz-like TYP (Garmin rendering rules).

The TYP from mkgmap's examples (typ-files/mapnik.txt) is used as the skeleton,
which keeps its POI icons and translated labels. Every polygon/line type listed
in POLYGONS/LINES below is re-drawn with the Mapy.cz-inspired palette, and the
custom types used by style/mapy (hiking route overlays etc.) are added.

mkgmap compiles the text file itself when it is passed as an input file, so
just re-run this script after changing colours.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "tools" / "mkgmap" / "examples" / "typ-files" / "mapnik.txt"
OUT = ROOT / "style" / "mapy-typ.txt"
RULES = ROOT / "style" / "mapy" / "inc" / "mapy_trails"

# --------------------------------------------------------------------------
# Palette - sampled from Mapy.cz outdoor (mapy.com) screenshots
# --------------------------------------------------------------------------
WATER = "#A8CFEC"
WATER_LINE = "#7FB8E4"
BROWN = "#8A6A45"          # tracks & paths
CASING = "#B8AFA2"         # grey edge of white roads

# Polygons: type -> (name or None to keep, fill) or (name, ("hatch", colour))
POLYGONS: dict[int, tuple] = {
    0x4B: ("Map background", "#F2F1EB"),
    0x02: (None, "#EBE0CD"), 0x03: (None, "#EBE0CD"), 0x10: (None, "#EBE0CD"),  # built-up: tan
    0x13: (None, "#D9C8AF"),            # buildings
    0x08: (None, "#EADCCB"), 0x0F: (None, "#EADCCB"), 0x12: (None, "#EADCCB"),
    0x0C: (None, "#E1DDD7"),            # industrial / quarry: grey
    0x05: (None, "#E6E3DD"), 0x06: (None, "#DCD7CF"),
    0x07: (None, "#E6E3E8"), 0x0E: (None, "#CDC8D2"),
    0x0A: (None, "#EFE6D3"), 0x0B: (None, "#EFE6D3"),
    0x50: (None, "#C9E1AC"),            # forest
    0x4F: (None, "#D4E7BD"),            # scrub
    0x1C: (None, "#DDEBC8"),            # meadow / grass
    0x15: (None, "#DDEBC8"), 0x1D: (None, "#DDEBC8"),
    0x17: (None, "#D2E7BA"),            # park
    0x16: (None, "#E4EFD5"),
    0x18: (None, "#D2E7BA"),
    0x19: (None, "#E0EECF"),            # pitch / sport
    0x1A: (None, "#D4E3C6"),            # cemetery
    0x20: (None, "#DDEBC8"),            # garden
    0x21: (None, "#ECE7D8"), 0x22: (None, "#E4DACA"), 0x23: (None, "#EBE3D3"),
    0x24: (None, "#E1DDD7"), 0x25: (None, "#ECE7DE"), 0x6B: (None, "#ECE7DE"),
    0x26: (None, "#EBE3D3"),
    0x4E: (None, "#E2ECCB"),            # orchard / vineyard / allotments
    0x4D: (None, "#EAF5FB"),            # glacier
    0x52: (None, "#E4E6C4"),
    0x53: (None, "#F0E7C8"),            # sand / beach
    0x6A: (None, "#DCD1C3"), 0x6C: (None, "#CFC9C3"),
    0x32: (None, WATER), 0x3B: (None, WATER), 0x3C: (None, WATER),
    0x3F: (None, WATER), 0x41: (None, WATER), 0x46: (None, WATER),
    0x47: (None, WATER), 0x48: (None, WATER), 0x09: (None, WATER),
    0x4C: (None, "#C4E0F2"),
    0x51: (None, ("hatch", "#6FA7D8")),  # wetland: blue dashes, transparent
}

# Lines: type -> dict(name, fill, border, width, bwidth, dash=(height, pattern) or
#                     bitmap=[rows], label=True)
L = dict
LINES: dict[int, dict] = {
    # Czech-style road hierarchy as on Mapy.cz: motorway orange, class I (primary)
    # orange-yellow, class II (secondary, e.g. 101/115) yellow, the rest white.
    0x01: L(fill="#EE8C3A", border="#B5601C", width=6),       # motorway
    0x02: L(fill="#F4A346", border="#BF7526", width=6),       # trunk
    0x03: L(fill="#F7C04A", border="#C08E26", width=5),       # primary
    0x04: L(fill="#F6DC4E", border="#BFA22C", width=5),       # secondary
    0x05: L(fill="#FFFFFF", border=CASING, width=4),          # tertiary
    0x06: L(fill="#FFFFFF", border=CASING, width=4),          # residential / unclassified
    0x0C: L(fill="#FFFFFF", border=CASING, width=4),          # roundabout
    0x07: L(fill="#FFFFFF", border="#C4BCB0", width=2),       # service / alley
    0x08: L(fill="#F6DC4E", border="#BFA22C", width=3),       # link roads
    0x09: L(fill="#EE8C3A", border="#B5601C", width=3),
    0x0B: L(fill="#F4A346", border="#BF7526", width=3),
    0x10801: L(fill="#F4A346", border="#BF7526", width=4),
    0x10802: L(fill="#F7C04A", border="#C08E26", width=4),
    0x10803: L(fill="#F6DC4E", border="#BFA22C", width=4),
    0x10804: L(fill="#FFFFFF", border=CASING, width=4),
    # double tracks / fire roads solid brown, rough tracks long dashes, known singletracks
    # thinner solid, other paths short dashes
    0x0E: L(name="Track (good)", fill=BROWN, width=3),
    0x0A: L(name="Track", fill=BROWN, width=3),
    0x0F: L(name="Track (rough)", fill=BROWN, dash=(2, "!!!!!!!!!!    ")),
    0x13: L(name="Singletrack", fill=BROWN, width=2),
    0x16: L(fill=BROWN, dash=(2, "!!!!    ")),
    0x12: L(name="Way with a marked trail", fill="#9A9A9A", width=1),   # the trail overlay covers it
    0x11: L(fill="#E04BD6", width=2),                          # cycleway: thin magenta
    0x10C06: L(fill="#C9C2B8", dash=(3, "!!!!!!!!!!      ")),  # construction
    0x14: L(fill="#6E6E6E", border="#FFFFFF", rail=True),      # railway
    # water
    0x18: L(fill=WATER_LINE, width=1),
    0x1F: L(fill=WATER_LINE, width=4),
    0x26: L(fill=WATER_LINE, dash=(2, "!!!!!!!!    ")),
    0x10A02: L(fill=WATER_LINE, dash=(2, "!!!!!!!!    ")),
    # contours: faint brown-grey, major a bit darker/thicker
    0x20: L(fill="#D2C4AE", width=1),
    0x21: L(fill="#C8B79C", width=1),
    0x22: L(fill="#BBA683", width=1),
    # boundaries (Mapy shows them very subtly)
    0x1C: L(fill="#B79FC4", dash=(1, "!!!!!!  !!  ")),
    0x1D: L(fill="#A58BB5", dash=(2, "!!!!!!!!  !!  ")),
    0x1E: L(fill="#8E6FA3", dash=(2, "!!!!!!!!!!  !!  ")),
    0x29: L(fill="#9A9A9A", width=1),                          # power line
    0x17: L(fill="#A39C93", width=1),                          # barriers
    0x1A: L(fill="#4F86C6", dash=(2, "!!!!!!!!    ")),
    0x1B: L(fill="#4F86C6", dash=(2, "!!!!!!!!    ")),
    # --- custom overlays ---
    0x10E04: L(name="Other route (pilgrimage, regional)", fill="#2E7D32", width=2),   # labelled with name
    0x10E05: L(name="Cycle route", fill="#E04BD6", dash=(3, "!!!!    ")),          # labelled with ref
    0x10E06: L(name="Ski route", fill="#3A86D9", dash=(2, "!!!!!!    ")),
    # educational trail: green dash-dot on both sides of the path (like Mapy's NS)
    0x10E07: L(name="Educational trail", fill="#1F8A1F", label=False,
               bitmap=["!!!!!!!!  !!  "] * 2 + [""] * 6 + ["!!!!!!!!  !!  "] * 2),
    # reserve you may not enter without a permit: red line with hatching on the inside
    0x10E08: L(name="No entry without permit", fill="#D0453A", label=False,
               bitmap=["!" * 32] * 2 + ["!!      "] * 4),
    # cycling: bike lane along a road (magenta dashes on the road), roads bikes should avoid (grey)
    0x10E09: L(name="Bike lane", fill="#E04BD6", label=False, dash=(2, "!!!!!!    ")),
    0x10E0A: L(name="No bikes (main road)", fill="#C9C9C9", border="#A3A3A3", width=5, label=False),
    0x10E0B: L(name="No bikes", fill="#B9B9B9", width=2, label=False),
    0x10E0C: L(name="Camino de Santiago", fill="#2E63C9", width=3),
}

# Least detailed Garmin resolution each type is drawn at (as in style/mapy), so the web preview
# drops the same details when zoomed out: web zoom = resolution - 8.
MIN_RES: dict[int, int] = {
    0x20: 24, 0x21: 22, 0x22: 21,                       # contours
    0x0E: 22, 0x0A: 22, 0x0F: 22, 0x13: 22, 0x16: 23, 0x12: 22,   # tracks, paths
    0x06: 22, 0x07: 23, 0x11: 22, 0x17: 24, 0x29: 21, 0x18: 22,
    0x10E09: 22, 0x10E0B: 22,
}
POI_MIN_RES: dict[int, int] = {     # as in style/mapy/points
    0x6616: 21, 0x6614: 22, 0x4C02: 22, 0x2F08: 21, 0x5000: 22, 0x6511: 22, 0x2C04: 22, 0x2A0E: 23,
    0x2A00: 23, 0x2E02: 23,
    0x11600: 22, 0x11601: 23, 0x11602: 21, 0x11603: 22, 0x11604: 22, 0x2F0B: 23,
    0x11605: 22, 0x11606: 22, 0x11607: 22, 0x11608: 22, 0x11609: 22, 0x1160A: 22,
}

# Marked hiking trails (KČT). A Garmin line bitmap only has one colour + transparent,
# so ways shared by k trails get k separate lines, each painted in its own "lane"
# (rows of the bitmap), which makes them appear side by side like on Mapy.cz.
TRAIL_COLOURS = [("red", "#D7141A"), ("blue", "#1E3FB4"), ("green", "#16901D"), ("yellow", "#F2C80F")]
LANE = 3            # px per lane when several trails share a way
SINGLE = 4          # px for a way with a single trail
TRAIL_BASE = 0x11100   # extended types: subtype (low byte) must be <= 0x1f
TRAIL_RES = 20


def trail_type(colour_idx: int, lane: int, k: int) -> int:
    i = colour_idx * 10 + (0, 1, 3, 6)[k - 1] + lane          # 0..39
    return TRAIL_BASE + (i // 32) * 0x100 + i % 32


def trail_lines() -> dict[int, dict]:
    out = {}
    for ci, (cname, col) in enumerate(TRAIL_COLOURS):
        for k in range(1, 5):
            for lane in range(k):
                if k == 1:
                    rows = ["!" * 32] * SINGLE
                else:
                    rows = [("!" * 32 if r // LANE == lane else "") for r in range(LANE * k)]
                out[trail_type(ci, lane, k)] = L(
                    name=f"Marked trail {cname}" + (f" ({lane + 1}/{k})" if k > 1 else ""),
                    fill=col, bitmap=rows, label=False)
    return out


def trail_rules() -> str:
    names = [c for c, _ in TRAIL_COLOURS]
    lines = ["# GENERATED by scripts/build_typ.py - do not edit by hand.",
             "# Coloured hiking trails; ways shared by several trails get side-by-side lanes.",
             "mkgmap:mapy_edu=yes [0x10e07 resolution %d continue]" % TRAIL_RES,
             "mkgmap:mapy_cycle=yes [0x10e05 resolution %d continue]" % TRAIL_RES,
             "mkgmap:mapy_ski=yes [0x10e06 resolution 22 continue]",
             "mkgmap:mapy_hike_other=yes & mkgmap:mapy_hike_red!=yes & mkgmap:mapy_hike_blue!=yes"
             " & mkgmap:mapy_hike_green!=yes & mkgmap:mapy_hike_yellow!=yes [0x10e04 resolution 21 continue]"]
    from itertools import combinations
    for k in range(4, 0, -1):
        for combo in combinations(range(4), k):
            cond = " & ".join(f"mkgmap:mapy_hike_{names[i]}=yes" for i in combo)
            neg = " & ".join(f"mkgmap:mapy_hike_{names[i]}!=yes" for i in range(4) if i not in combo)
            full = cond + (" & " + neg if neg else "")
            for lane, ci in enumerate(combo):
                lines.append(f"{full} [{fmt_type(trail_type(ci, lane, k))} resolution {TRAIL_RES} continue]")
    return "\n".join(lines) + "\n"


# Polygon draw order (1 = bottom). Unlisted types keep mapnik's order.
DRAW_ORDER = {
    1: [0x4B, 0x3D],
    2: [0x02, 0x03, 0x10, 0x07, 0x0A, 0x0B, 0x04, 0x11, 0x16, 0x1C, 0x52, 0x53, 0x26, 0x4D],
    3: [0x15, 0x1D, 0x4E, 0x4F, 0x18, 0x1A, 0x20, 0x21, 0x22, 0x23, 0x24, 0x08, 0x0C, 0x0F, 0x12, 0x09],
    4: [0x50, 0x17, 0x19, 0x25, 0x6B],
    5: [0x32, 0x3B, 0x3C, 0x3F, 0x41, 0x46, 0x47, 0x48, 0x4C, 0x05, 0x51],
    6: [0x06, 0x0E, 0x6A],
    7: [0x13, 0x6C],
}


# --------------------------------------------------------------------------
# Global tone: Mapy.cz colours are soft. 1.0 = palette as written above,
# lower = greyer. Applied to every colour of the palette (TYP and web preview).
# --------------------------------------------------------------------------
SATURATION = 0.78


def tone(hex_col: str, sat: float = SATURATION) -> str:
    import colorsys
    h = hex_col.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    hh, ll, ss = colorsys.rgb_to_hls(r, g, b)
    r, g, b = colorsys.hls_to_rgb(hh, ll, ss * sat)
    return "#%02X%02X%02X" % tuple(round(x * 255) for x in (r, g, b))


def _apply_tone():
    for t, (name, fill) in list(POLYGONS.items()):
        POLYGONS[t] = (name, (fill[0], tone(fill[1])) if isinstance(fill, tuple) else tone(fill))
    for spec in LINES.values():
        for k in ("fill", "border"):
            if spec.get(k) and spec[k] != "#FFFFFF":
                spec[k] = tone(spec[k])
    TRAIL_COLOURS[:] = [(n, tone(c)) for n, c in TRAIL_COLOURS]


_apply_tone()


# --------------------------------------------------------------------------
# Style table for the browser preview (same colours / widths / lanes as the TYP)
# --------------------------------------------------------------------------
def _dash(pat: str) -> list[int] | None:
    if not pat.strip() or set(pat) == {"!"}:
        return None
    runs, cur, n = [], pat[0], 0
    for ch in pat:
        if ch == cur:
            n += 1
        else:
            runs.append(n); cur, n = ch, 1
    runs.append(n)
    if pat[0] == " ":
        runs = runs[1:] + runs[:1]
    if len(runs) % 2:      # pattern starts and ends with paint: merge the wrap-around
        runs[0] += runs.pop()
    return runs


def _bitmap_strokes(rows: list[str], colour: str) -> list[dict]:
    """Group consecutive identical non-empty rows into strokes with an offset."""
    h, out, i = len(rows), [], 0
    while i < h:
        if not rows[i].strip():
            i += 1
            continue
        j = i
        while j + 1 < h and rows[j + 1] == rows[i]:
            j += 1
        width = j - i + 1
        out.append({"color": colour, "width": width, "offset": (i + j + 1) / 2 - h / 2,
                    "dash": _dash(rows[i])})
        i = j + 1
    return out


def line_strokes(s: dict) -> list[dict]:
    fill, border = s["fill"], s.get("border")
    if s.get("rail"):
        return [{"color": fill, "width": 3}, {"color": border, "width": 1, "dash": [8, 8]}]
    if s.get("bitmap"):
        return _bitmap_strokes(s["bitmap"], fill)
    if s.get("dash"):
        h, pat = s["dash"]
        if pat is None:
            return [{"color": border, "width": h}, {"color": fill, "width": h - 2}]
        return [{"color": fill, "width": h, "dash": _dash(pat)}]
    w = s.get("width", 1)
    if border:
        bw = s.get("bwidth", 1)
        return [{"color": border, "width": w + 2 * bw, "casing": True}, {"color": fill, "width": w}]
    return [{"color": fill, "width": w}]


def style_table() -> dict:
    lines = dict(LINES)
    lines.update(trail_lines())
    order = {}
    for lvl, types in DRAW_ORDER.items():
        for t in types:
            order[t] = lvl
    return {
        "saturation": SATURATION,
        "background": POLYGONS[0x4B][1],
        "polygons": {hex(t): {"color": f[1] if isinstance(f, tuple) else f, "hatch": isinstance(f, tuple),
                              "order": order.get(t, 3)} for t, (_, f) in POLYGONS.items()},
        "lines": {hex(t): line_strokes(s) for t, s in lines.items()},
        "minzoom": {hex(t): r - 8 for t, r in MIN_RES.items()},
        "poi_minzoom": {hex(t): r - 8 for t, r in POI_MIN_RES.items()},
        "trail_colours": [n for n, _ in TRAIL_COLOURS],
        "icons": {hex(c): {"name": n, "rows": r,
                           "palette": {k: (tone(v) if v != "#FFFFFF" else v) for k, v in pal.items()}}
                  for c, (n, pal, r) in POI_ICONS.items()},
    }


def fmt_type(t: int) -> str:
    return f"0x{t:02x}" if t < 0x100 else f"0x{t:05x}"


def block_lines_from_orig(block: str) -> list[str]:
    """Keep the (translated) String lines of an original definition."""
    return [l for l in block.splitlines() if re.match(r"String\d*=", l)]


def polygon_block(t: int, spec, orig: str | None) -> str:
    name, fill = spec
    out = ["[_polygon]", f"type={fmt_type(t)}"]
    strings = block_lines_from_orig(orig) if orig else []
    if name:
        strings = [f"String={name}"] + [s for s in strings if not s.startswith("String=")]
    out += strings or [f"String=Area {fmt_type(t)}"]
    out += ["ExtendedLabels=Y", "FontStyle=NoLabel (invisible)", "CustomColor=No"]
    if isinstance(fill, tuple):  # pattern with transparent background
        _, col = fill
        out.append('Xpm="32 32 2 1"')
        out.append(f'"! c {col}"')
        out.append('"  c none"')
        for row in range(32):
            if row % 6 == 0:
                off = (row // 6) % 2 * 8
                line = (" " * off + ("!!!!!!" + " " * 10) * 3)[:32]
            else:
                line = " " * 32
            out.append(f'"{line}"')
    else:
        out += ['Xpm="0 0 1 0"', f'"1 c {fill}"']
    out.append("[end]")
    return "\n".join(out)


def line_block(t: int, s: dict, orig: str | None) -> str:
    out = ["[_line]", f"type={fmt_type(t)}" if t < 0x100 else f"type={fmt_type(t)}"]
    out.append("UseOrientation=" + ("Y" if s.get("rail") else "N"))
    fill, border = s["fill"], s.get("border")
    if s.get("rail"):
        out += ['Xpm="32 3 2 1"', f'"! c {fill}"', f'"# c {border}"',
                '"' + "!" * 32 + '"', '"' + ("!" * 8 + "#" * 8) * 2 + '"', '"' + "!" * 32 + '"']
    elif s.get("bitmap"):
        rows = s["bitmap"]
        out += [f'Xpm="32 {len(rows)} 2 1"', f'"! c {fill}"', '"  c none"']
        for r in rows:
            r = (r * (32 // max(1, len(r)) + 1))[:32] if r else ""
            out.append('"' + r.ljust(32) + '"')
    elif s.get("dash"):
        h, pat = s["dash"]
        if pat is None:  # solid bitmap with border rows (yellow trail)
            out += [f'Xpm="32 {h} 2 1"', f'"! c {fill}"', f'"# c {border}"']
            for r in range(h):
                out.append('"' + ("#" if r in (0, h - 1) else "!") * 32 + '"')
        else:
            pat = (pat * (32 // len(pat) + 1))[:32]
            out += [f'Xpm="32 {h} 2 1"', f'"! c {fill}"', '"  c none"']
            out += [f'"{pat}"'] * h
    elif border:
        out += [f"LineWidth={s.get('width', 3)}", f"BorderWidth={s.get('bwidth', 1)}",
                'Xpm="0 0 2 0"', f'"1 c {fill}"', f'"2 c {border}"']
    else:
        out += [f"LineWidth={s.get('width', 1)}", 'Xpm="0 0 1 0"', f'"1 c {fill}"']
    strings = block_lines_from_orig(orig) if orig else []
    if s.get("name"):
        strings = [f"String={s['name']}"] + [x for x in strings if not x.startswith("String=")]
    out += strings or [f"String=Line {fmt_type(t)}"]
    out += ["ExtendedLabels=Y",
            "FontStyle=" + ("SmallFont" if s.get("label", True) else "NoLabel (invisible)"),
            "CustomColor=No", "[end]"]
    return "\n".join(out)


# --------------------------------------------------------------------------
# POI icons (Garmin point code -> name, palette, pixel rows). '.' = transparent.
# Kept small and simple: Edge screens are ~250-480 px wide.
# --------------------------------------------------------------------------
_BIKE = [
    "...............",
    "..........##...",
    "......####.#...",
    ".......#..####.",
    "...####.#.#....",
    "..#...##.#.###.",
    ".#...#.##.##..#",
    ".#..#..#.#.#..#",
    ".#.....#...#..#",
    "..#...#.....##.",
    "...###.........",
]


def _boxed(glyph: list[str], pad: int = 1) -> list[str]:
    """Glyph ('#') in white on a filled rounded square ('B')."""
    w = len(glyph[0]) + 2 * pad
    rows = ["." + "B" * (w - 2) + "."] + ["B" * w for _ in range(pad - 1)]
    for g in glyph:
        rows.append("B" * pad + g.replace(".", "B").replace("#", "W") + "B" * pad)
    rows += ["B" * w for _ in range(pad - 1)] + ["." + "B" * (w - 2) + "."]
    return rows


def _plate() -> list[str]:
    """A trail plate like the preview's badge: white, with a frame and a bar along the bottom in the trail colour."""
    return ["C" * 13] + ["CWWWWWWWWWWWC"] * 5 + ["C" * 13] * 3


POI_ICONS: dict[int, tuple] = {
    0x5000: ("Drinking water", {"#": "#2E7FD0", "W": "#FFFFFF"}, [
        ".....#.....", ".....#.....", "....###....", "....###....", "...#####...",
        "..#######..", "..##W####..", ".###W#####.", ".###W#####.", ".#########.",
        "..#######..", "...#####...", ]),
    0x6511: ("Spring", {"#": "#2E7FD0", "W": "#FFFFFF"}, [
        "..#######..", ".#########.", "##WWWWWWW##", "##W#####W##", "##W#WWW#W##",
        "##W#W#W#W##", "##W#WWW#W##", "##W#####W##", "##WWWWWWW##", ".#########.", "..#######..", ]),
    0x2C04: ("Viewpoint", {"#": "#D0271D", "W": "#FFFFFF"}, [   # red star in a circle
        "....#####....", "..##WWWWW##..", ".#WWWW#WWWW#.", ".#W#WW#WW#W#.", "#WWW#W#W#WWW#",
        "#WWWW###WWWW#", "#W#########W#", "#WWWW###WWWW#", "#WWW#W#W#WWW#", ".#W#WW#WW#W#.",
        ".#WWWW#WWWW#.", "..##WWWWW##..", "....#####....", ]),
    0x2F08: ("Train station", {"B": "#2B2B2B", "W": "#FFFFFF"}, _boxed([   # train front, white on dark tile
        "..#####..", ".#######.", ".#.....#.", ".#.....#.", ".#######.",
        ".#######.", ".##.#.##.", ".#######.", "..#...#..", ".#.....#."])),
    0x2A0E: ("Cafe", {"#": "#7A4A23", "W": "#FFFFFF", "B": "#FFFFFF"}, [
        "...#..#..#...", "..#..#..#....", "...#..#..#...", ".............", "##########...",
        "##########.##", "##########..#", "##########..#", ".########.##.", "..######.....",
        "...####......", "#############", ]),
    0x11600: ("Bike shop", {"B": "#C8379F", "W": "#FFFFFF"}, _boxed(_BIKE)),
    0x11601: ("Bike repair station", {"B": "#C8379F", "W": "#FFFFFF"}, _boxed([
        "....##..", "...#....", "...#..#.", "..####..", ".###....", "###.....", "##......", "#......."])),
    0x11602: ("Bike park", {"B": "#3D8B37", "W": "#FFFFFF"}, _boxed(_BIKE)),
    0x2A00: ("Restaurant", {"B": "#C8641E", "W": "#FFFFFF"}, _boxed([     # fork and knife
        "#.#.#..#", "#.#.#.##", "#.#.#.##", "#####.##", ".###..##", "..#...##", "..#....#", "..#....#",
        "..#....#"])),
    0x2E02: ("Groceries", {"B": "#C8641E", "W": "#FFFFFF"}, _boxed([      # shopping basket
        "...##...", "..#..#..", ".#....#.", "########", "########", ".#.#.#.#", ".#.#.#.#", "..#####."])),
    0x11604: ("Camino de Santiago", {"B": "#1F4FC4", "Y": "#F7C416"}, [     # yellow shell on blue, as on the signs
        ".BBBBBBBBBBBBB.", "BBBBBBBBBYBBBBB", "BBBBBBBBYBBBBBB", "BBBBYBBYBBBBBYB", "BBBBYBYBBBBYYBB",
        "BBBBYYBBBYYBBBB", "BBBYYYYYYBBBBBB", "BBYYYYYYYYYYYYB", "BBBYYYYYYBBBBBB", "BBBBYYBBBYYBBBB",
        "BBBBYBYBBBBYYBB", "BBBBYBBYBBBBBYB", "BBBBBBBBYBBBBBB", "BBBBBBBBBYBBBBB", ".BBBBBBBBBBBBB.", ]),
    **{t: (f"Trail plate ({k})", {"W": "#FFFFFF", "C": c}, _plate()) for t, k, c in (
        (0x11605, "red", "#D7141A"), (0x11606, "blue", "#1E3FB4"), (0x11607, "green", "#16901D"),
        (0x11608, "yellow", "#F2C80F"), (0x11609, "other", "#8E44AD"))},
    0x1160A: ("Cycle route plate", {"W": "#FFFFFF", "C": "#E04BD6"}, _plate()),
    0x11603: ("Shelter", {"#": "#7A4A23", "W": "#FFFFFF"}, [     # brown hut: roof and open front
        ".....#.....", "....###....", "...#####...", "..#######..", ".#########.", "###########",
        ".#WWWWWWW#.", ".#W#####W#.", ".#W#...#W#.", ".#W#...#W#.", ".#W#...#W#.", ".#########.", ]),
    0x2F0B: ("Parking", {"B": "#2F6FC2", "W": "#FFFFFF"}, _boxed([
        "######.", "##...##", "##...##", "##...##", "######.", "##.....", "##.....", "##....."], pad=2)),
    0x6616: ("Peak", {"#": "#3A3A3A"}, [
        "....#....", "...###...", "...###...", "..#####..", "..#####..", ".#######.", "#########", ]),
    0x6614: ("Saddle", {"#": "#3A3A3A"}, [
        "#.......#", "##.....##", ".##...##.", "..#####..", ]),
    0x4C02: ("Guidepost", {"#": "#6B4E2E", "Y": "#F5D23C"}, [     # small yellow dot: least clutter at junctions
        "..###..", ".#YYY#.", "#YYYYY#", "#YYYYY#", "#YYYYY#", ".#YYY#.", "..###..", ]),
}


def poi_block(code: int, name: str, pal: dict, rows: list[str]) -> str:
    chars = sorted({c for r in rows for c in r if c != "."})
    t, sub = (code >> 8, code & 0xFF) if code < 0x10000 else ((code >> 8) & 0xFFF, code & 0xFF)
    out = ["[_point]", f"type=0x{t:03x}", f"subtype=0x{sub:02x}", f"String={name}",
           "ExtendedLabels=Y", "FontStyle=SmallFont", "CustomColor=No",
           f'DayXpm="{len(rows[0])} {len(rows)} {len(chars) + 1} 1"']
    out += [f'"{c} c {tone(pal[c]) if pal[c] != "#FFFFFF" else pal[c]}"' for c in chars] + ['". c none"']
    out += [f'"{r}"' for r in rows] + ["[end]"]
    return "\n".join(out)


def poi_key(code: int) -> int:
    """Key used by parse_type() for mapnik.txt point blocks."""
    return code | 0x10000


def parse_type(block: str) -> int:
    t = int(re.search(r"^type=(0x[0-9a-fA-F]+)", block, re.M).group(1), 16)
    sub = re.search(r"^subtype=(0x[0-9a-fA-F]+)", block, re.M)
    if sub:
        t = 0x10000 | (t << 8) | int(sub.group(1), 16)
    return t


def main() -> int:
    if not SRC.exists():
        print(f"missing {SRC} - run scripts/setup.sh first", file=sys.stderr)
        return 1
    text = SRC.read_text(encoding="utf-8-sig")

    # header: keep [_comments]/[_id]
    id_block = re.search(r"\[_id\].*?\[End\]", text, re.S).group(0)
    orig_poly = {parse_type(m.group(0)): m.group(0)
                 for m in re.finditer(r"\[_polygon\].*?\[end\]", text, re.S)}
    orig_line = {parse_type(m.group(0)): m.group(0)
                 for m in re.finditer(r"\[_line\].*?\[end\]", text, re.S)}
    points = [m.group(0) for m in re.finditer(r"\[_point\].*?\[end\]", text, re.S)]
    orig_order = [(int(a, 16), int(b)) for a, b in
                  re.findall(r"Type=(0x[0-9a-fA-F]+),(\d+)", re.search(r"\[_drawOrder\].*?\[End\]", text, re.S).group(0))]

    order: dict[int, int] = {t: lvl for t, lvl in orig_order}
    for lvl, types in DRAW_ORDER.items():
        for t in types:
            order[t] = lvl
    for t in POLYGONS:
        order.setdefault(t, 3)

    parts = [
        "; Mapy.cz-inspired TYP for custom-garmin-maps (generated by scripts/build_typ.py)",
        "; Based on mkgmap examples/typ-files/mapnik.txt (GPL v2/v3).",
        "", id_block, "", "[_drawOrder]",
    ]
    parts += [f"Type={fmt_type(t) if t < 0x100 else hex(t)},{lvl}" for t, lvl in sorted(order.items(), key=lambda x: (x[1], x[0]))]
    parts += ["[End]", ""]

    for t in sorted(set(orig_poly) | set(POLYGONS)):
        parts.append(polygon_block(t, POLYGONS[t], orig_poly.get(t)) if t in POLYGONS else orig_poly[t])
    LINES.update(trail_lines())
    for t in sorted(set(orig_line) | set(LINES)):
        parts.append(line_block(t, LINES[t], orig_line.get(t)) if t in LINES else orig_line[t])

    for code, (name, pal, rows) in POI_ICONS.items():
        parts.append(poi_block(code, name, pal, rows))
    ours = {poi_key(c) for c in POI_ICONS}
    parts += [p for p in points if parse_type(p) not in ours]

    OUT.write_text("\n".join(parts) + "\n", encoding="utf-8")
    RULES.write_text(trail_rules(), encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)} and {RULES.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
