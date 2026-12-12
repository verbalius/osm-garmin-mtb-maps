/* Live Garmin style preview: draws real OSM data for the visible area with the
   same rules/palette as the generated map (see preview.py / scripts/build_typ.py). */
(() => {
  "use strict";
  const { map, store } = window.cgm;
  const MIN_ZOOM = 13, MAX_CELLS = 36, CELL_W = 0.05, CELL_H = 0.03, CONCURRENCY = 3, SCALE = 1.25;

  let on = store.get("preview", false);
  let style = null;
  const group = L.layerGroup();
  const poiGroups = {};             // category -> layerGroup (toggled by the POI checkboxes)
  const iconCache = {};
  const cells = new Map();          // key -> "loading" | "done" | "error"
  const seen = new Set();           // feature ids already drawn (cells overlap)
  const queue = [];
  let active = 0;

  // ---------------------------------------------------------------- panes & renderers
  const Z = { contour: 405, water: 410, prot: 415, casing: 420, minor: 425, road: 430, route: 440 };
  const renderers = {};
  function pane(name, z) {
    if (!map.getPane(name)) { map.createPane(name).style.zIndex = z; map.getPane(name).style.pointerEvents = "none"; }
    return renderers[name] || (renderers[name] = L.canvas({ pane: name, padding: 0.3 }));
  }
  for (let i = 1; i <= 9; i++) pane("pv-poly" + i, 300 + i);
  for (const [k, z] of Object.entries(Z)) pane("pv-" + k, z);
  if (!map.getPane("pv-label")) { map.createPane("pv-label").style.zIndex = 580; map.getPane("pv-label").style.pointerEvents = "none"; }

  const T = (s) => parseInt(s, 16);
  function linePane(t) {
    const n = T(t);
    if (n >= 0x20 && n <= 0x22) return "pv-contour";
    if ([0x18, 0x1f, 0x26, 0x10a02].includes(n)) return "pv-water";
    if (n === 0x10e08) return "pv-prot";
    if ([0x16, 0x0a, 0x0e, 0x0f, 0x12, 0x13, 0x11, 0x07, 0x10c06].includes(n)) return "pv-minor";
    if (n >= 0x10e00) return "pv-route";
    return "pv-road";
  }

  // ---------------------------------------------------------------- UI (switch on the map, top right)
  const ctl = L.control({ position: "topright" });
  ctl.onAdd = () => {
    const d = L.DomUtil.create("div", "leaflet-bar pv-control");
    d.innerHTML = '<label class="pv-switch" title="Draw the visible area in the style of the Garmin map (approximate)">' +
      '<input id="pv-on" type="checkbox" role="switch"> Garmin preview</label><div id="pv-status"></div>';
    L.DomEvent.disableClickPropagation(d); L.DomEvent.disableScrollPropagation(d);
    return d;
  };
  ctl.addTo(map);
  const toggle = document.getElementById("pv-on");
  const statusEl = document.getElementById("pv-status");
  toggle.checked = on;
  toggle.onchange = () => { on = toggle.checked; store.set("preview", on); update(); };
  const setStatus = (t, cls = "") => { statusEl.textContent = t; statusEl.className = cls; };
  const friendly = (e) => {
    const m = e.message || String(e);
    return /failed to fetch|networkerror|load failed/i.test(m) ? "the map builder server is not reachable" : m;
  };

  // ---------------------------------------------------------------- failed cells: a visible "unavailable" tile
  const errTiles = new Map();   // key -> layer
  let failSvg = null;
  function failRenderer() {
    if (!map.getPane("pvfail")) { map.createPane("pvfail").style.zIndex = 450; map.getPane("pvfail").style.pointerEvents = "none"; }
    return failSvg || (failSvg = L.svg({ pane: "pvfail" }));
  }
  function markFailed(key, blockedCell = false) {
    if (errTiles.has(key) || !on) return;
    const [x, y] = key.split(",").map(Number);
    const b = [[y * CELL_H, x * CELL_W], [(y + 1) * CELL_H, (x + 1) * CELL_W]];
    const g = L.layerGroup([
      L.rectangle(b, { renderer: failRenderer(), className: "pv-fail", weight: 1, interactive: false }),
      L.marker([(y + .5) * CELL_H, (x + .5) * CELL_W], { pane: "pvfail", interactive: false,
        icon: L.divIcon({ className: "pv-fail-label", iconSize: null,
          html: blockedCell ? "<b>Disabled</b><span>Russia and Belarus: war against Ukraine</span>"
            : "<b>Garmin preview unavailable here</b><span>Move the map to retry</span>" }) }),
    ]).addTo(map);
    errTiles.set(key, g);
  }
  function unmarkFailed(key) { const g = errTiles.get(key); if (g) { map.removeLayer(g); errTiles.delete(key); } }
  function clearFailed() { for (const k of [...errTiles.keys()]) unmarkFailed(k); }
  let lastError = "", blockedMsg = "";

  // ---------------------------------------------------------------- base layer handling
  let hiddenBase = null;
  function showBase(show) {
    const base = window.cgm.base();
    if (!show && base) { base.setOpacity(0); hiddenBase = base; }
    if (show && hiddenBase) { hiddenBase.setOpacity(1); hiddenBase = null; }
    map.getContainer().style.background = show || !style ? "" : style.background;
  }
  map.on("baselayerchange", () => { if (hiddenBase) { hiddenBase.setOpacity(1); hiddenBase = null; } update(); });

  // ---------------------------------------------------------------- zoom levels
  // Like the device, small details only appear when zoomed in: each layer goes into a sub-group
  // for the zoom it starts at (from the style's resolutions), shown or hidden on zoom.
  const zoomGroups = {};
  const PLACE_ZOOM = { village: 13, suburb: 14, hamlet: 15, neighbourhood: 16, quarter: 16, locality: 16, isolated_dwelling: 16 };
  function addAt(z, layer) {
    z = z || 0;
    let g = zoomGroups[z];
    if (!g) { g = zoomGroups[z] = L.layerGroup(); if (map.getZoom() >= z) group.addLayer(g); }
    g.addLayer(layer);
  }
  function syncZoom() {
    const zoom = map.getZoom();
    for (const [z, g] of Object.entries(zoomGroups)) {
      if (zoom >= +z) { if (!group.hasLayer(g)) group.addLayer(g); }
      else if (group.hasLayer(g)) group.removeLayer(g);
    }
  }
  map.on("zoomend", syncZoom);

  // ---------------------------------------------------------------- drawing
  function drawCell(data) {
    const polys = data.polygons.slice().sort((a, b) => (style.polygons[a.t]?.order || 3) - (style.polygons[b.t]?.order || 3));
    for (const p of polys) {
      if (seen.has(p.id)) continue;
      const st = style.polygons[p.t];
      if (!st) continue;
      seen.add(p.id);
      const depth = p.g.type === "Polygon" ? 1 : 2;
      const ll = L.GeoJSON.coordsToLatLngs(p.g.coordinates, depth);
      const r = pane("pv-poly" + Math.min(9, st.order), 300 + st.order);
      addAt(p.t === "0x13" ? 16 : 0, L.polygon(ll, { renderer: r, stroke: false, fillColor: st.color, fillOpacity: st.hatch ? 0.35 : 1, interactive: false }));
    }
    // major roads last so they end up on top; casings into their own pane
    const lines = data.lines.concat(data.overlays).sort((a, b) => T(b.t) - T(a.t));
    for (const l of lines) {
      if (seen.has(l.id)) continue;
      const strokes = style.lines[l.t];
      if (!strokes) continue;
      seen.add(l.id);
      const ll = l.c.map(([x, y]) => [y, x]);
      const pn = linePane(l.t);
      for (const s of strokes) {
        const p = s.casing ? "pv-casing" : pn;
        addAt(style.minzoom && style.minzoom[l.t], L.polyline(ll, {
          renderer: renderers[p], color: s.color, weight: s.width * SCALE, opacity: 1,
          dashArray: s.dash ? s.dash.map((v) => v * SCALE).join(" ") : null,
          offset: (s.offset || 0) * SCALE, lineCap: s.dash ? "butt" : "round", lineJoin: "round", interactive: false,
        }));
      }
    }
    for (const lb of data.labels) {
      if (lb.k === "poi") { drawPoi(lb); continue; }
      const id = "L" + lb.k + lb.n + lb.c.join();
      if (seen.has(id)) continue;
      seen.add(id);
      let html;
      if (lb.k === "place") html = `<span class="pv-place pv-${lb.r}">${esc(lb.n)}</span>`;
      else if (lb.k === "route") html = `<span class="pv-badge" style="--c:${esc(lb.col)}">${esc(lb.n)}</span>`;
      else continue;
      addAt(lb.k === "route" ? 14 : PLACE_ZOOM[lb.r], L.marker([lb.c[1], lb.c[0]], {
        pane: "pv-label", interactive: false, keyboard: false,
        icon: L.divIcon({ className: "pv-label", html, iconSize: null }),
      }));
    }
  }
  function iconUrl(code) {
    if (iconCache[code]) return iconCache[code];
    const ic = style.icons[code];
    if (!ic) return null;
    const c = document.createElement("canvas");
    c.width = ic.rows[0].length; c.height = ic.rows.length;
    const ctx = c.getContext("2d");
    ic.rows.forEach((row, y) => [...row].forEach((ch, x) => {
      if (ch !== "." && ic.palette[ch]) { ctx.fillStyle = ic.palette[ch]; ctx.fillRect(x, y, 1, 1); }
    }));
    return (iconCache[code] = { url: c.toDataURL(), w: c.width, h: c.height });
  }
  function drawPoi(lb) {
    const id = "P" + lb.id + lb.i;
    if (seen.has(id)) return;
    const ic = iconUrl(lb.i);
    if (!ic) return;
    seen.add(id);
    const s = 1.5, w = ic.w * s, h = ic.h * s;
    const g = poiGroups[lb.cat] || (poiGroups[lb.cat] = L.layerGroup());
    poiAt(g, (style.poi_minzoom && style.poi_minzoom[lb.i]) || 0).addLayer(L.marker([lb.c[1], lb.c[0]], {
      pane: "pv-label", interactive: false, keyboard: false,
      icon: L.divIcon({ className: "pv-label", iconSize: [w, h], iconAnchor: [w / 2, h / 2],
        html: `<img class="pv-poi" src="${ic.url}" width="${w}" height="${h}">` +
              (lb.n ? `<span class="pv-poiname" style="left:${w + 2}px">${esc(lb.n)}</span>` : "") }),
    }));
    syncPois();
  }
  // POIs per category, each split by the zoom they start at
  function poiAt(cat, z) {
    cat._z = cat._z || {};
    if (!cat._z[z]) { cat._z[z] = L.layerGroup(); if (map.getZoom() >= z) cat.addLayer(cat._z[z]); }
    return cat._z[z];
  }
  map.on("zoomend", () => {
    const zoom = map.getZoom();
    for (const cat of Object.values(poiGroups))
      for (const [z, g] of Object.entries(cat._z || {})) {
        if (zoom >= +z) { if (!cat.hasLayer(g)) cat.addLayer(g); } else if (cat.hasLayer(g)) cat.removeLayer(g);
      }
  });
  function syncPois() {
    const sel = new Set((window.cgm.selectedPois && window.cgm.selectedPois()) || []);
    sel.add("always");
    for (const [cat, g] of Object.entries(poiGroups)) {
      if (sel.has(cat)) { if (!group.hasLayer(g)) group.addLayer(g); }
      else if (group.hasLayer(g)) group.removeLayer(g);
    }
  }
  function legendIcons() {
    if (!style) return;
    document.querySelectorAll(".poi-icon[data-poi]").forEach((sp) => {
      const ic = iconUrl(style.poi_icons[sp.dataset.poi]);
      if (ic && !sp.firstChild) sp.innerHTML = `<img src="${ic.url}" alt="">`;
    });
  }
  window.addEventListener("cgm:pois", () => { syncPois(); legendIcons(); });
  fetch("/api/preview/style").then((r) => r.json()).then((st) => { style = style || st; legendIcons(); }).catch(() => {});

  const esc = (s) => String(s || "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  // ---------------------------------------------------------------- loading
  function pump() {
    while (active < CONCURRENCY && queue.length) {
      const key = queue.shift();
      if (!on) { cells.delete(key); continue; }
      active++;
      const [x, y] = key.split(",");
      fetch(`/api/preview/cell?x=${x}&y=${y}`)
        .then((r) => r.json().then((d) => { if (!r.ok) throw Object.assign(new Error(d.error || r.statusText), { blocked: !!d.blocked }); return d; }))
        .then((d) => { cells.set(key, "done"); unmarkFailed(key); drawCell(d); })
        .catch((e) => {
          if (e.blocked) { cells.set(key, "blocked"); blockedMsg = e.message; markFailed(key, true); return; }
          cells.set(key, "error"); lastError = friendly(e); markFailed(key); console.warn("preview cell", key, e);
        })
        .finally(() => { active--; pump(); report(); });
    }
    report();
  }
  function report() {
    if (!on) return setStatus("");
    if (map.getZoom() < MIN_ZOOM) return setStatus(`Zoom in to see the preview (level ${MIN_ZOOM}+).`);
    const pending = queue.length + active;
    const errors = [...cells.values()].filter((v) => v === "error").length;
    const blockedCells = [...cells.values()].filter((v) => v === "blocked").length;
    if (pending) setStatus(`Loading ${pending} part(s)… The first preview of a region downloads its OSM data and can take a few minutes.`);
    else if (errors) setStatus(`${errors} part(s) of the view could not be previewed: ${lastError}. Move the map to retry.`, "warnc");
    else if (blockedCells) setStatus(blockedMsg, "warnc");
    else setStatus("");
  }

  async function update() {
    if (!on) { map.removeLayer(group); showBase(true); queue.length = 0; clearFailed(); return report(); }
    if (!style) {
      try { style = await (await fetch("/api/preview/style")).json(); }
      catch (e) { setStatus(`Preview unavailable: ${friendly(e)}.`, "warnc"); return; }
    }
    if (map.getZoom() < MIN_ZOOM) { map.removeLayer(group); showBase(true); clearFailed(); return report(); }
    group.addTo(map);
    showBase(false);
    const b = map.getBounds();
    const x0 = Math.floor(b.getWest() / CELL_W), x1 = Math.floor(b.getEast() / CELL_W);
    const y0 = Math.floor(b.getSouth() / CELL_H), y1 = Math.floor(b.getNorth() / CELL_H);
    const want = [];
    const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
    for (let x = x0; x <= x1; x++) for (let y = y0; y <= y1; y++) want.push([x, y]);
    want.sort((a, b) => Math.hypot(a[0] - cx, a[1] - cy) - Math.hypot(b[0] - cx, b[1] - cy));   // centre first
    queue.length = 0;
    for (const [x, y] of want.slice(0, MAX_CELLS)) {
      const key = `${x},${y}`;
      if (!cells.has(key) || cells.get(key) === "error") { cells.set(key, "loading"); unmarkFailed(key); queue.push(key); }
    }
    // cells dropped from the queue by a newer view must be retried later
    for (const [k, v] of cells) if (v === "loading" && !queue.includes(k)) cells.delete(k);
    pump();
  }
  // re-queue keys that were in flight and finished get 'done'; ones removed above get reloaded on next update
  map.on("moveend", update);

  // reload the palette (e.g. after editing build_typ.py) by toggling the preview off/on
  toggle.addEventListener("change", () => { if (!on) { style = null; group.clearLayers(); for (const k in zoomGroups) delete zoomGroups[k]; seen.clear(); cells.clear();
    for (const k of Object.keys(poiGroups)) delete poiGroups[k]; for (const k of Object.keys(iconCache)) delete iconCache[k]; } });

  update();
})();
