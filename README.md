# OSM Garmin MTB maps

**Build your own Garmin map for any area, in a few clicks, from OpenStreetMap.**
Coloured marked trails, contour lines, hill shading and the points of interest a rider needs, styled after the
Mapy.cz outdoor map. Made for the Garmin Edge, and works on any Garmin that takes a `gmapsupp.img`.

**Website:** <https://verbalius.github.io/osm-garmin-mtb-maps/>

![Live preview of the Garmin style with a selected area](docs/screenshots/hero.jpg)

## Why

The maps that come with a Garmin Edge are made for road cycling. Forest tracks, singletracks and the
red / blue / green / yellow marked trails that Central European riders navigate by are faint or missing.
This app draws the map the way an outdoor map should look, from current OSM data, for exactly the area you ride.

* **Marked trails in colour.** Hiking trails are red, blue, green or yellow (KČT style, from `osmc:symbol`). Where trails
  share a way, the colours run side by side, as on Mapy.cz. Cycle and MTB routes are magenta, labelled with their numbers.
  Plates in the trail's colours with the route number (PR 1, GR 11 …) stand along the trails every couple
  of kilometres, readable on a small screen, instead of text along the line. Where a trail follows a road, the
  road is drawn thin grey so the trail colour stays visible. The Camino de Santiago is a blue line with a
  blue-and-yellow shell sign every 1.5 km; where it shares a way with a marked trail, the trail keeps its colour.
  Only reserves you may not enter without a permit get a (red) border.
* **Terrain.** Contour lines from 10 to 100 m and hill shading.
* **Outdoor look.** Light-green forests, a cream background, roads from orange to white, solid brown fire roads and known
  singletracks, dashed rough tracks and paths, magenta bike lanes, and grey roads where bikes are not welcome.
  Fewer details when zoomed out.
* **Useful POIs.** You choose which to include: drinking water and springs, viewpoints, train stations, cafés,
  restaurants, groceries, bike shops, bike parks, parking, and shelters and huts. Peaks, saddles and guideposts are always included.
* **Routable.** The Edge can calculate routes on OSM roads, tracks and paths, and search addresses.
* **Preview before you build.** A switch on the map draws the visible area in the Garmin style.

## Quick start with Docker

```bash
git clone https://github.com/verbalius/osm-garmin-mtb-maps.git
cd osm-garmin-mtb-maps
./scripts/docker.sh
```

The script builds the image and starts it; `./scripts/docker.sh --no-build` starts the last build again, and
`PORT=9000` picks another port. Downloads stay in the `gmb-cache` volume, built maps in `./output`. By hand:

```bash
docker build -t osm-garmin-mtb-maps --build-arg APP_COMMIT="$(git rev-parse --short HEAD)" --build-arg APP_DATE="$(git log -1 --format=%cs)" .
docker run --rm -p 8765:8765 -v gmb-cache:/app/cache -v "$PWD/output:/app/output" osm-garmin-mtb-maps
```

Open <http://localhost:8765>. The image includes everything: Java, mkgmap, splitter, osmium and pyhgtmap.
Downloads are kept in the `gmb-cache` volume, and finished maps appear in `./output`.

## Making a map

### 1. Select the area

![Selecting regions, with neighbours to add](docs/screenshots/region.jpg)

* **Search** for a place. Suggestions appear as you type. Use the arrow button to jump to your location.
* Draw the area as a **Polygon**, a **Rectangle**, or use **This view**.
* Or add a **Country** or **Region** (state, province, kraj …) at the centre of the map. You can also choose
  **Add area** on a search result.
* Every tool adds to the area, and everything is merged into one map: for example a region plus a polygon over
  the trails just across its border. Click a piece on the map to delete it.
* Sea farther than 2 km from the coast is left out of drawn shapes too, so you can draw roughly along a coast.
  - The chosen areas and their neighbours appear as chips. Click a neighbour to add it, and a selected area to remove it.
  - **Border extension** (default 0 km) reaches over the border into the next country or region. The sea is always
    cut to 2 km from the coast, so coastal areas don't fill the map with water.
  - Small islands are left out by default. If the area has some, you can include them with **Include small islands**.

Drag the corners to adjust the area. For a polygon, drag the small handle in the middle of an edge to add a corner,
and click a corner to remove it. To delete the area, click inside it and use the trash button (or press Delete).

![Place suggestions while typing](docs/screenshots/search.jpg)

### 2. Choose options

Map name (until you type one, it is named after the countries or regions, or the nearest large town), contour interval, hill shading, routing and the points of interest to include.
All points of interest are on by default except parking lots.

### 3. Build and copy to the device

![Finished builds (hovering one dims everything outside its area) and the About section](docs/screenshots/builds.jpg)

Click **Build Garmin map** and follow the progress in **Builds**. Hover over a build to see its area on the map. If a build
fails or you cancel it, **Restart** picks up where it stopped: the steps it had finished (data, contour lines,
Garmin tiles) are reused, as long as their files are still in the build's `work/` folder.
When it's done:

1. Connect the Garmin by USB, or put its microSD card in the computer.
2. Copy `…-gmapsupp.img` into the `Garmin/` folder. If a `gmapsupp.img` is already there, keep it and give the new
   file a different name. Most devices load any `*.img` file in that folder.
3. On the device, enable the new map and disable other maps for the same area (see the Edge notes below).

A small town takes a minute or two. A region of 10,000 km² or more takes longer, because the app first downloads the
regional extract.

## Install without Docker (macOS / Linux)

You need Java 17+, [uv](https://docs.astral.sh/uv/), `curl` and `unzip`.

```bash
./scripts/setup.sh
uv run python server.py --open
```

`setup.sh` downloads [mkgmap](https://www.mkgmap.org.uk/) and splitter into `tools/`, installs `osmium-tool` with
Homebrew when it can, and creates the Python environment with [pyhgtmap](https://github.com/agrenott/pyhgtmap)
for contour lines.

## Garmin Edge notes

* Enable the map in each activity profile you ride with. On the Edge MTB, 540/840 and 1040/1050 it is
  **Settings → Activity Profiles → [profile] → Navigation → Map → Map Information**; on older Edges,
  **Menu → Settings → Map → Map Information**. Turn the new map on and **turn off the built-in Garmin Cycle
  Map/TopoActive for the same area**.
  Otherwise the built-in map draws on top.
* On Edges with **Map Theme** (Edge 530/830/1030/1040/540/840/1050), use theme *None* or *Classic*.
  The "High contrast" and "Mountain bike" themes override the map's colours.
* To show more paths when zoomed out, set *Map Detail* to *More*.
* Hill shading shows on Edges that support it (Edge 1030 Plus/1040/1050/540/840).
* Each map name gets its own **Family ID**, so several maps can be on the device together, and a rebuild with the
  same name replaces the old one. Two maps with the same ID hide each other; if you set the ID by hand (under
  *Advanced*), use a different one for each map.
* **The map is not in Map Information?**
  * The file must be directly in `Garmin/` on the device (not in a subfolder) and end in `.img`.
  * Maps built before 11 December 2026 have Unicode labels, which the Edge MTB (and some other Garmins) do not show,
    and all have family ID 4321. Press **Rebuild** on them. Labels now use code page 1252 (Western European), the
    only one the Edge MTB reads: á, é, í, ü keep their accents, letters it lacks lose them (ř → r, ě → e).
    Cyrillic names are written in Latin letters with the Ukrainian national romanisation (Київ → Kyiv,
    Львів → Lviv, Запоріжжя → Zaporizhzhia; the tables are in `data/translit`, made by `scripts/build_translit.py`).
    Turn on *Unicode labels* under *Advanced* only for a device known to show Unicode maps.
  * The Edge MTB, 540/840 and 1040/1050 connect over MTP, so on a Mac copy the file with
    [OpenMTP](https://openmtp.ganeshrvel.com/) or Android File Transfer, and wait for the copy to finish before unplugging.
    Check that the file on the device is the same size as the download.
  * Unplug and restart the Edge: it reads the maps when it starts.

## Where the data comes from

| What | Source |
|---|---|
| OSM data, areas up to 4,000 km² | [Overpass API](https://overpass-api.de/), with no big downloads |
| OSM data, larger areas, or when Overpass is busy | The smallest [Geofabrik](https://download.geofabrik.de/) extracts covering the area (never a whole continent), cut with `osmium` and cached for 7 days |
| Elevation | Viewfinder Panoramas / SRTM, cached in `cache/hgt/` |
| Boundaries and place search | [Nominatim](https://nominatim.org/) and [Photon](https://photon.komoot.io/) |
| Land and sea outline | [Natural Earth](https://www.naturalearthdata.com/) 1:10m land |

Environment variables:

* `OVERPASS_URL`: try your own Overpass server first.
* `JAVA_MEM` (default `4g`): set `JAVA_MEM=8g` for very large areas.

## Tweaking the style

* `style/mapy/` holds the mkgmap style rules: the mkgmap default style plus trail overlays, track grades,
  guideposts and POI options.
* `scripts/build_typ.py` holds the colour palette and the POI icons. Edit it and run
  `python3 scripts/build_typ.py` to regenerate `style/mapy-typ.txt`. To see the change, switch the map preview off and on.

To look at a built map on a computer, use [QMapShack](https://github.com/Maproom/qmapshack) or Garmin BaseCamp.

```
server.py          HTTP server and JSON API (Python standard library)
builder.py         build pipeline: download → contours → splitter → mkgmap
region.py          country and region boundaries, border extension, sea trimming
blocked.py         Russia/Belarus check (see below)
preview.py         live style preview
web/               the browser UI (Leaflet)
style/             mkgmap style and TYP source
scripts/           setup, Docker start script, TYP generator, polygon check
```

## Russia and Belarus

Maps of Russia and Belarus are disabled because of the war they started against Ukraine. Search doesn't suggest
places there, their boundaries can't be selected, and they aren't previewed. A drawn area that lies mostly in them
can't be built; one that only crosses into them, or a border extension, stops at their border.
Crimea and all other occupied territories are Ukraine, as under international law, and work normally.
The outline used for this is `data/blocked-countries.geojson` (OpenStreetMap, ODbL).

## Licence

This project is licensed under the **GNU General Public License v3.0 or later** (see [LICENSE](LICENSE)).
The style in `style/mapy/` is derived from the mkgmap default style, and the TYP source from mkgmap's
example TYP files, both distributed under the GPL.

Map data © OpenStreetMap contributors, available under the [ODbL](https://www.openstreetmap.org/copyright).
Maps you build contain that data and must keep the attribution.

This project is not affiliated with or endorsed by Seznam.cz / Mapy.com or Garmin. "Mapy.cz-like" only
describes the general look; no Mapy.cz assets or data are used.
