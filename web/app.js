/* Garmin map builder – browser UI */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const store = {
    get: (k, d) => { try { return JSON.parse(localStorage.getItem("cgm:" + k)) ?? d; } catch { return d; } },
    set: (k, v) => localStorage.setItem("cgm:" + k, JSON.stringify(v)),
  };
  let status = { overpass_max_km2: 4000, hard_max_km2: 250000, osmium: false };

  // ---------------------------------------------------------------- map
  const map = L.map("map", { zoomControl: true }).setView(store.get("view", [50.08, 14.42, 8]).slice(0, 2), store.get("view", [0, 0, 8])[2]);
  const osm = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, attribution: "© OpenStreetMap contributors",
  });
  const topo = L.tileLayer("https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png", {
    maxZoom: 17, attribution: "© OpenStreetMap contributors, SRTM | © OpenTopoMap (CC-BY-SA)",
  });
  const layers = { "OpenStreetMap": osm, "OpenTopoMap": topo };
  const layerCtl = L.control.layers(layers, {}, { collapsed: true, position: "bottomright" }).addTo(map);
  osm.addTo(map);
  map.createPane("sel").style.zIndex = 590;
  // appearance (sidebar only; the map is always light)
  const themeSeg = document.getElementById("theme");
  const paintTheme = () => themeSeg.querySelectorAll("button").forEach((b) =>
    b.classList.toggle("on", b.dataset.t === document.documentElement.dataset.theme));
  themeSeg.addEventListener("click", (ev) => {
    const t = ev.target.closest("button")?.dataset.t;
    if (!t) return;
    document.documentElement.dataset.theme = t;
    localStorage.setItem("cgm.theme", t);
    paintTheme();
  });
  paintTheme();

  window.cgm = { map, layerCtl, store, base: () => [osm, topo].find((l) => map.hasLayer(l)) };
  L.control.scale({ imperial: false }).addTo(map);

  // ---------------------------------------------------------------- locate me
  map.createPane("me").style.zIndex = 620;
  const meLayer = L.layerGroup().addTo(map);
  const locBtn = $("btn-locate");
  locBtn.onclick = () => {
    if (!navigator.geolocation) { locBtn.title = "Location is not available in this browser"; locBtn.classList.add("err"); return; }
    locBtn.classList.remove("err"); locBtn.classList.add("busy");
    map.locate({ setView: false, enableHighAccuracy: true, timeout: 15000, maximumAge: 30000 });
  };
  map.on("locationfound", (e) => {
    const a = locBtn;
    a.classList.remove("busy", "err"); a.classList.add("on"); a.title = "Show my location";
    meLayer.clearLayers();
    L.circle(e.latlng, { radius: e.accuracy, pane: "me", color: "#007aff", weight: 1, opacity: .5,
      fillColor: "#007aff", fillOpacity: .1, interactive: false }).addTo(meLayer);
    L.circleMarker(e.latlng, { radius: 7, pane: "me", color: "#fff", weight: 3, fillColor: "#007aff",
      fillOpacity: 1, interactive: false }).addTo(meLayer);
    map.flyTo(e.latlng, Math.round(Math.max(map.getZoom(), Math.min(15, map.getBoundsZoom(e.bounds)))), { duration: .8 });
  });
  map.on("locationerror", (e) => {
    const a = locBtn;
    a.classList.remove("busy", "on"); a.classList.add("err");
    a.title = e.code === 1 ? "Location permission denied - allow it in the browser's site settings" : "Could not get your location";
  });

  map.on("moveend", () => { const c = map.getCenter(); store.set("view", [c.lat, c.lng, map.getZoom()]); });

  // ---------------------------------------------------------------- selection: drawn shapes
  // The selection is the union of boundary areas (`region`, below) and any number of drawn
  // rectangles and polygons. Every tool adds to it; the trash button removes one piece.
  const SEL_STYLE = { color: "#d8261c", weight: 2, fillOpacity: 0.04, dashArray: "6 4", pane: "sel", interactive: false };
  const handleIcon = (cls) => L.divIcon({ className: cls, iconSize: [12, 12] });
  const shapes = [];   // { kind: "rect" | "poly", layer, handles, mids, mover }
  // Overlapping pieces are shown merged: one outline from the server, the pieces themselves hidden
  // (a piece shows its own outline only while it is being dragged, until the new outline arrives).
  const HIDDEN = { opacity: 0, fillOpacity: 0 };
  let merged = null;
  function showPieces(on) {
    for (const l of [...shapes.map((s) => s.layer), ...(region ? [region.layer] : [])]) l.setStyle(on ? { ...SEL_STYLE, opacity: 1, fillColor: SEL_STYLE.color } : HIDDEN);
  }
  // While a shape is edited: it is drawn solid and filled, the other pieces as plain outlines,
  // and the old merged outline fades to a faint ghost until the new one arrives.
  const EDIT_STYLE = { color: "#d8261c", weight: 2.5, opacity: 1, fillColor: "#d8261c", fillOpacity: 0.15, dashArray: null };
  const OTHER_STYLE = { ...SEL_STYLE, opacity: 0.8, fillOpacity: 0.06 };
  function startEdit(s) {
    current = s; dragging = true;
    for (const l of [...shapes.map((x) => x.layer), ...(region ? [region.layer] : [])]) l.setStyle(OTHER_STYLE);
    s.layer.setStyle(EDIT_STYLE);
    if (merged) merged.setStyle({ opacity: 0.3, fillOpacity: 0, dashArray: "2 6" });
  }
  function setMerged(outline) {
    if (merged) { map.removeLayer(merged); merged = null; }
    if (outline) merged = L.polygon(toLatLngs(outline), SEL_STYLE).addTo(map);
    showPieces(!outline);
  }
  let current = null;  // the shape drawn or edited last (North/West/East/South edit it when it's a rectangle)
  const shapePts = (s) => s.layer.getLatLngs()[0];
  const rectCorners = (b) => [b.getNorthWest(), b.getNorthEast(), b.getSouthEast(), b.getSouthWest()];
  function bboxFromBounds(b) {
    return { w: b.getWest(), s: b.getSouth(), e: b.getEast(), n: b.getNorth() };
  }
  function addShape(kind, latlngs, fit = false) {
    hideTrash(); selChangedAt = Date.now();
    const s = { kind, layer: L.polygon(latlngs, SEL_STYLE).addTo(map), handles: [], mids: [], mover: null };
    s.mover = L.marker([0, 0], { draggable: true, icon: handleIcon("move-handle"), zIndexOffset: 1000, title: "Drag to move" }).addTo(map);
    let start = null, startPts = null;
    s.mover.on("dragstart", () => { current = s; startEdit(s); start = s.mover.getLatLng(); startPts = shapePts(s).map((p) => L.latLng(p.lat, p.lng)); });
    s.mover.on("drag", () => {
      const q = s.mover.getLatLng(), dLat = q.lat - start.lat, dLng = q.lng - start.lng;
      s.layer.setLatLngs(startPts.map((p) => [p.lat + dLat, p.lng + dLng]));
      placeHandles(s, false); syncSoon();
    });
    s.mover.on("dragend", saveShapes);
    shapes.push(s); current = s;
    rebuildHandles(s);
    if (fit) map.fitBounds(s.layer.getBounds().pad(0.15));
    saveShapes(true); paintSelMode();
    return s;
  }
  function rebuildHandles(s) {
    [...s.handles, ...s.mids].forEach((m) => map.removeLayer(m));
    s.handles = []; s.mids = [];
    const n = shapePts(s).length;
    for (let i = 0; i < n; i++) {
      const v = L.marker([0, 0], { draggable: true, icon: handleIcon("corner-handle"), zIndexOffset: 1000,
        title: s.kind === "rect" ? "Drag to resize" : "Drag to move this corner · click to remove it" }).addTo(map);
      v.on("dragend", saveShapes);
      if (s.kind === "rect") {
        let opp = null;   // the opposite corner stays put
        v.on("dragstart", () => { current = s; startEdit(s); opp = shapePts(s)[(i + 2) % 4]; });
        v.on("drag", () => { s.layer.setLatLngs(rectCorners(L.latLngBounds(v.getLatLng(), opp))); placeHandles(s, false, i); syncSoon(); });
      } else {
        v.on("dragstart", () => { current = s; startEdit(s); });
        v.on("drag", () => { const a = shapePts(s); a[i] = v.getLatLng(); s.layer.setLatLngs(a); placeHandles(s, false, i); syncSoon(); });
        v.on("click", () => {
          const a = shapePts(s);
          if (a.length <= 3) return;
          a.splice(i, 1); s.layer.setLatLngs(a); rebuildHandles(s); saveShapes();
        });
        // ghost handle in the middle of each edge: drag it to add a corner
        const m = L.marker([0, 0], { draggable: true, icon: L.divIcon({ className: "mid-handle", iconSize: [9, 9] }), zIndexOffset: 900, title: "Drag to add a corner" }).addTo(map);
        let idx = -1;
        m.on("dragstart", () => { current = s; startEdit(s); const a = shapePts(s); idx = i + 1; a.splice(idx, 0, m.getLatLng()); s.layer.setLatLngs(a); });
        m.on("drag", () => { const a = shapePts(s); a[idx] = m.getLatLng(); s.layer.setLatLngs(a); syncSoon(); });
        m.on("dragend", () => { rebuildHandles(s); saveShapes(); });
        s.mids.push(m);
      }
      s.handles.push(v);
    }
    placeHandles(s, true);
  }
  function placeHandles(s, includeMover, skip = -1) {
    const a = shapePts(s);
    s.handles.forEach((v, i) => { if (i !== skip) v.setLatLng(a[i]); });
    s.mids.forEach((m, i) => {
      const p = a[i], q = a[(i + 1) % a.length];
      m.setLatLng([(p.lat + q.lat) / 2, (p.lng + q.lng) / 2]);
    });
    if (includeMover || skip >= 0) s.mover.setLatLng(s.layer.getBounds().getCenter());
  }
  // While a shape is being edited, the summary and the merged outline (a server round trip that
  // trims the sea) wait until editing has paused for a second.
  let syncTimer = null, dragging = false;
  function syncSoon(ms = 1000) {
    clearTimeout(syncTimer);
    syncTimer = setTimeout(() => (dragging ? syncSoon(ms) : syncInputs()), ms);
  }
  function saveShapes(now = false) {
    dragging = false;
    shapes.forEach((s) => placeHandles(s, true));
    store.set("shapes", shapes.map((s) => ({ kind: s.kind, pts: shapePts(s).map((p) => [p.lat, p.lng]) })));
    if (now) { clearTimeout(syncTimer); syncInputs(); } else syncSoon();
  }
  // overlapping drawn shapes become one polygon; corners inside the other shape are dropped
  function mergeShapes(groups) {
    const gone = new Set();
    const add = [];
    for (const g of groups) {
      if (g.members.some((i) => !shapes[i] || gone.has(i))) continue;
      g.members.forEach((i) => gone.add(i));
      add.push(g.ring.map(([x, y]) => [y, x]));
    }
    if (!add.length) return false;
    const drop = [...gone].map((i) => shapes[i]);
    hideTrash();
    for (const s of drop) {
      map.removeLayer(s.layer);
      [...s.handles, ...s.mids, s.mover].forEach((m) => m && map.removeLayer(m));
      shapes.splice(shapes.indexOf(s), 1);
    }
    add.forEach((ll) => addShape("poly", ll));      // the last one becomes the current shape
    return true;
  }
  function removeShape(s) {
    map.removeLayer(s.layer);
    [...s.handles, ...s.mids, s.mover].forEach((m) => m && map.removeLayer(m));
    shapes.splice(shapes.indexOf(s), 1);
    if (current === s) current = shapes[shapes.length - 1] || null;
    saveShapes(true); paintSelMode();
  }
  function getBBox() {
    let b = null;
    for (const l of [...shapes.map((s) => s.layer), ...(region ? [region.layer] : [])]) {
      b = b ? b.extend(l.getBounds()) : L.latLngBounds(l.getBounds().getSouthWest(), l.getBounds().getNorthEast());
    }
    return b ? bboxFromBounds(b) : null;
  }
  // boundary areas as MultiPolygon coords (null without any); drawn shapes go separately
  const getPolygon = () => (region ? region.data.polygon : null);
  const getShapes = () => shapes.map((s) => ({ kind: s.kind, ring: shapePts(s).map((p) => [+p.lng.toFixed(6), +p.lat.toFixed(6)]) }));

  // ---------------------------------------------------------------- selection: administrative region
  let region = null;   // { data (from /api/region), layer }
  const toLatLngs = (geom) => {   // drawn ring or MultiPolygon coords -> Leaflet latlngs
    if (typeof geom[0][0] === "number") return geom.map(([x, y]) => [y, x]);
    const mp = typeof geom[0][0][0] === "number" ? [geom] : geom;
    return mp.map((poly) => poly.map((ring) => ring.map(([x, y]) => [y, x])));
  };
  function resetNeighbours() { chipEls.clear(); $("region-chips").innerHTML = ""; }
  function clearRegion() {
    if (!region) return;
    resetNeighbours();
    map.removeLayer(region.layer); region = null;
    paintOverlap();
  }
  // drawn rectangles and polygons, listed with the countries and regions; a click deletes one
  function renderShapeChips() {
    const box = $("shape-chips");
    box.innerHTML = "";
    const count = { rect: 0, poly: 0 }, total = { rect: 0, poly: 0 };
    shapes.forEach((s) => total[s.kind]++);
    for (const s of shapes) {
      const b = s.layer.getBounds(), lat = b.getCenter().lat;
      const wkm = (b.getEast() - b.getWest()) * 111.32 * Math.cos(lat * Math.PI / 180), hkm = (b.getNorth() - b.getSouth()) * 110.57;
      const n = ++count[s.kind], num = total[s.kind] > 1 ? ` ${n}` : "";
      const c = document.createElement("button");
      c.type = "button"; c.className = "chip sel";
      c.textContent = s.kind === "rect" ? `Rectangle${num} · ${wkm.toFixed(1)} × ${hkm.toFixed(1)} km`
        : `Polygon${num} · ${Math.round(ringKm2(shapePts(s))).toLocaleString()} km²`;
      c.title = "Click to remove it from the map area";
      c.onmouseenter = () => s.layer.setStyle({ weight: (SEL_STYLE.weight || 2) + 3 });
      c.onmouseleave = () => s.layer.setStyle({ weight: SEL_STYLE.weight || 2 });
      c.onclick = () => removeShape(s);
      box.appendChild(c);
    }
    $("region-box").hidden = !region && !shapes.length;
  }
  function paintOverlap() {
    if (typeof paintIslands === "function") paintIslands();
    $("buffer_km").disabled = !region;
    $("overlap-row").classList.toggle("off", !region);
  }
  // One chip list: selected areas (filled) and neighbour suggestions (outlined).
  // Chips never move - clicking toggles one in place, new suggestions are appended.
  let neighToken = 0;
  const chipEls = new Map();   // osm -> chip element
  function areaChip(osm, name, title) {
    const c = document.createElement("button");
    c.type = "button"; c.className = "chip"; c.dataset.osm = osm; c.textContent = name;
    c.title = title || name;
    c.onclick = () => {
      const on = !c.classList.contains("sel");
      const selectedCount = $("region-chips").querySelectorAll(".chip.sel").length;
      if (!on && selectedCount <= 1) { removeRegion(); return; }   // removing the last area removes the boundary part
      c.classList.toggle("sel", on);
      c.classList.add("pending");
      changeAreas((ids) => (on ? (ids.includes(osm) ? ids : [...ids, osm]) : ids.filter((o) => o !== osm)));
    };
    chipEls.set(osm, c);
    $("region-chips").appendChild(c);
    return c;
  }
  function renderRegionBox() {
    const d = region.data;
    $("region-box").hidden = false;
    const selected = new Set(d.areas.map((a) => a.osm));
    for (const a of d.areas) (chipEls.get(a.osm) || areaChip(a.osm, a.name, a.full_name));
    for (const [osm, c] of chipEls) {
      c.classList.toggle("sel", selected.has(osm));
      c.classList.remove("pending");
      c.title = !selected.has(osm) ? `Add ${c.textContent} to the map`
        : `${c.textContent} - click to remove`;
    }
    const status = $("neigh-status");
    status.textContent = "· looking for neighbours…";
    const token = ++neighToken;
    fetch(`/api/region/neighbours?osm=${encodeURIComponent(d.osm)}&zoom=${d.zoom}`)
      .then((r) => r.json().then((j) => { if (!r.ok) throw new Error(j.error || r.statusText); return j; }))
      .then((list) => {
        if (token !== neighToken) return;
        for (const n of list) if (!chipEls.has(n.osm)) areaChip(n.osm, n.name, `Add ${n.name} to the map`);
        status.textContent = chipEls.size > selected.size ? "· click to add or remove" : "· no neighbours found";
      })
      .catch((e) => { if (token === neighToken) status.textContent = `· could not look up neighbours (${e.message})`; });
  }
  function setRegion(data, fit = false) {
    if (region) map.removeLayer(region.layer);       // replacing areas: keep the neighbour chips
    hideTrash(); selChangedAt = Date.now();
    region = { data, layer: L.polygon(toLatLngs(data.polygon), SEL_STYLE).addTo(map) };
    $("buffer_km").value = data.buffer_km;
    paintOverlap();
    renderRegionBox();
    if (fit) map.fitBounds(region.layer.getBounds().pad(0.1));
    store.set("region", { osm: data.osm, buffer: data.buffer_km });
    store.set("buffer_km", data.buffer_km);
    syncInputs(); paintSelMode();
  }
  let regionToken = 0;
  async function loadRegion(osm, buffer, fit = true) {
    const info = $("area-info"), token = ++regionToken;
    // while a region is shown, don't touch the text (that would shift the chips under the cursor)
    if (region) $("region-box").classList.add("loading");
    else { info.textContent = "Loading boundary…"; info.className = "hint"; }
    try {
      const r = await fetch(`/api/region?osm=${encodeURIComponent(osm)}&buffer=${encodeURIComponent(buffer)}` +
        `&islands=${$("islands").checked ? 1 : 0}`);
      const d = await r.json();
      if (!r.ok) throw apiError(d, r);
      if (token !== regionToken) return;           // a newer request is on its way
      pendingIds = null;
      setRegion(d, fit);
    } catch (e) {
      if (token !== regionToken) return;
      pendingIds = null;
      if (e.blocked) showBlocked(info, e);
      else { info.textContent = `Could not load the boundary: ${e.message}`; info.className = "hint bad"; }
    } finally {
      if (token === regionToken) $("region-box").classList.remove("loading");
    }
  }
  // Country, Region and search results add an area to the selection (false when it's already there)
  // returns the loading promise, or false when the area is already selected
  function addArea(osm) {
    if (!region) { resetNeighbours(); return loadRegion(osm, bufferKm(), true); }
    const ids = pendingIds || region.data.osm.split(",");
    if (ids.includes(osm)) return false;
    pendingIds = [...ids, osm];
    clearTimeout(pendingTimer);
    return loadRegion(pendingIds.join(","), region.data.buffer_km, true);
  }
  // several quick clicks on neighbour chips (or ×) are combined into one update
  let pendingIds = null, pendingTimer = null;
  function changeAreas(fn) {
    pendingIds = fn(pendingIds || region.data.osm.split(","));
    clearTimeout(pendingTimer);
    pendingTimer = setTimeout(() => { if (pendingIds && pendingIds.length) loadRegion(pendingIds.join(","), region.data.buffer_km, false); }, 450);
  }
  $("buffer_km").value = store.get("buffer_km", 0);
  $("buffer_km").addEventListener("change", () => {
    const v = Math.max(0, Math.min(50, parseFloat($("buffer_km").value) || 0));
    $("buffer_km").value = v;
    store.set("buffer_km", v);
    if (region) loadRegion(region.data.osm, v, false);
  });
  // small islands (parts under 5% of the largest one) are left out unless this is ticked
  $("islands").checked = store.get("islands", false);
  $("islands").addEventListener("change", () => {
    store.set("islands", $("islands").checked);
    if (region) loadRegion(region.data.osm, region.data.buffer_km, false);
  });
  function paintIslands() {
    const i = region && region.data.islands;
    $("islands-row").hidden = !(i && i.count);
    if (i && i.count) $("islands-label").textContent =
      `Include ${i.count} small island${i.count > 1 ? "s" : ""} (${Math.round(i.km2).toLocaleString()} km²)`;
  }
  const bufferKm = () => Math.max(0, Math.min(50, parseFloat($("buffer_km").value) || 0));
  // errors from the server; "blocked" = Russia/Belarus (disabled because of the war against Ukraine)
  const apiError = (d, r) => Object.assign(new Error(d.error || r.statusText), { blocked: !!d.blocked });
  const showBlocked = (el, e) => { el.textContent = e.message; el.className = "hint bad blocked"; };
  async function regionAtCentre(level, btn) {
    if (btn.classList.contains("busy")) return;
    btn.classList.add("busy"); btn.setAttribute("aria-busy", "true");
    stopPolyDraw(); setDrawing(false);
    const c = map.getCenter(), info = $("area-info");
    info.textContent = `Finding the ${level} at the centre of the map…`; info.className = "hint";
    try {
      const r = await fetch(`/api/region/at?lat=${c.lat}&lon=${c.lng}&level=${level}`);
      const d = await r.json();
      if (!r.ok) throw apiError(d, r);
      const loading = addArea(d.osm);
      if (loading) await loading; else syncInputs();
    } catch (e) { if (e.blocked) showBlocked(info, e); else { info.textContent = e.message; info.className = "hint bad"; } }
    finally { btn.classList.remove("busy"); btn.removeAttribute("aria-busy"); }
  }
  $("btn-country").onclick = (ev) => regionAtCentre("country", ev.currentTarget);
  $("btn-region").onclick = (ev) => regionAtCentre("region", ev.currentTarget);

  // ---------------------------------------------------------------- selection summary
  function ringKm2(a) {   // spherical polygon area of [LatLng]
    const R = 6371, rad = Math.PI / 180; let sum = 0;
    for (let i = 0; i < a.length; i++) {
      const p = a[i], q = a[(i + 1) % a.length];
      sum += (q.lng - p.lng) * rad * (2 + Math.sin(p.lat * rad) + Math.sin(q.lat * rad));
    }
    return Math.abs(sum) * R * R / 2;
  }
  // a quick estimate (overlaps counted twice); the server answers with the merged area
  const estimateKm2 = () => (region ? region.data.area_km2 : 0) + shapes.reduce((t, s) => t + ringKm2(shapePts(s)), 0);
  function renderInfo(a, note = "") {
    const bb = getBBox(), info = $("area-info");
    const wkm = (bb.e - bb.w) * 111.32 * Math.cos(((bb.n + bb.s) / 2) * Math.PI / 180), hkm = (bb.n - bb.s) * 110.57;
    const plural = (n, w) => `${n} ${w}${n > 1 ? "s" : ""}`;
    const parts = [];
    if (region) parts.push(`${plural(region.data.areas.length, "area")} + ${region.data.buffer_km} km border extension`);
    const nr = shapes.filter((s) => s.kind === "rect").length, np = shapes.length - nr;
    if (!region && shapes.length === 1) parts.push(nr ? `${wkm.toFixed(1)} × ${hkm.toFixed(1)} km` : `Polygon, ${shapePts(shapes[0]).length} corners`);
    else {
      if (nr) parts.push(plural(nr, "rectangle"));
      if (np) parts.push(plural(np, "polygon"));
    }
    let msg = parts.join(" + ") + `  ·  ${Math.round(a).toLocaleString()} km²` +
      (!region && np === 1 && !nr ? `  (within ${wkm.toFixed(1)} × ${hkm.toFixed(1)} km)` : "") +
      (region && region.data.blocked_clipped ? " · stops at the Russian/Belarusian border" : "") + note;
    let cls = "hint", ok = true;
    if (a > status.hard_max_km2) { msg += " — too large"; cls = "hint bad"; ok = false; }
    else if (a > status.overpass_max_km2) {
      if (status.osmium) msg += " — large: will download a Geofabrik extract (can take a while)";
      else { msg += " — large for Overpass; install osmium-tool for big areas"; cls = "hint warnc"; }
    } else if (a > 1500) { msg += " — Overpass download may take a few minutes"; }
    info.textContent = msg; info.className = cls;
    $("btn-build").disabled = !ok;
    autoNameSoon(a);
  }

  // ---------------------------------------------------------------- automatic map name
  // Until the user types a name of their own, the map is named after the area: the countries or regions
  // added, else the largest city or town near the middle of the drawn area (the region for big areas).
  // Clearing the field goes back to the automatic name.
  let nameCustom = store.get("name_custom", null);
  if (nameCustom === null) {
    const v = (store.get("opts", {}).name || "").trim();
    nameCustom = !!v && v !== "OSM Mapy";
  }
  let nameTimer = null, nameKey = "", autoName = "";
  $("name").addEventListener("input", () => {
    const v = $("name").value.trim();
    nameCustom = !!v && v !== autoName;
    store.set("name_custom", nameCustom);
    if (!v) { nameKey = ""; autoNameSoon(estimateKm2(), 0); }
  });
  function setAutoName(n) {
    if (nameCustom || !n) return;
    autoName = n.slice(0, 40);
    $("name").value = autoName;
    const o = store.get("opts", {}); o.name = autoName; store.set("opts", o);
  }
  function autoNameSoon(km2, ms = 800) {
    clearTimeout(nameTimer);
    if (nameCustom) return;
    nameTimer = setTimeout(() => nameArea(km2).catch(() => {}), ms);
  }
  async function nameArea(km2) {
    const bb = getBBox();
    if (!bb) return;
    if (region) return setAutoName(region.data.name.split(",").map((x) => x.trim()).join(" + "));
    const lat = (bb.n + bb.s) / 2, lon = (bb.e + bb.w) / 2;
    const key = [lat.toFixed(2), lon.toFixed(2), Math.round(Math.log2(km2 + 1))].join();
    if (key === nameKey) return;
    nameKey = key;
    const rev = async (zoom) => {
      const r = await fetch(`https://nominatim.openstreetmap.org/reverse?format=jsonv2&zoom=${zoom}&lat=${lat.toFixed(4)}&lon=${lon.toFixed(4)}`);
      const a = (await r.json()).address || {};
      return a.state || a.region || a.county || a.state_district || a.country;
    };
    if (km2 > 5000) return setAutoName(await rev(5));
    // the largest place near the middle: a city if there is one around, else the nearest town
    const halfDiagKm = Math.hypot((bb.e - bb.w) * 111.32 * Math.cos(lat * Math.PI / 180), (bb.n - bb.s) * 110.57) / 2;
    const radius = Math.min(50, Math.max(15, Math.round(halfDiagKm)));
    let best = null;
    try {
      const r = await fetch(`https://photon.komoot.io/reverse?lat=${lat.toFixed(4)}&lon=${lon.toFixed(4)}` +
        `&osm_tag=place:city&osm_tag=place:town&radius=${radius}&limit=15`);
      const fs = (await r.json()).features || [];
      const dist = (f) => Math.hypot(f.geometry.coordinates[0] - lon, f.geometry.coordinates[1] - lat);
      const cities = fs.filter((f) => f.properties.osm_value === "city" && dist(f) * 111 < radius / 2);
      best = (cities.length ? cities : fs).sort((x, y) => dist(x) - dist(y))[0];
    } catch { /* fall back to the region */ }
    setAutoName(best ? best.properties.name : await rev(8));
  }
  function syncInputs() {
    renderShapeChips();
    const bb = getBBox();
    // North/West/East/South show the rectangle being edited, else the whole selection
    const r = current && current.kind === "rect" ? bboxFromBounds(current.layer.getBounds()) : bb;
    for (const k of ["n", "w", "e", "s"]) $(k).value = r ? r[k].toFixed(4) : "";
    if (!bb) {
      clearTimeout(checkTimer); checkSeq++; setMerged(null);
      $("area-info").textContent = "Draw rectangles or polygons on the map, or add a country or region. Everything you add is merged.";
      $("area-info").className = "hint"; $("btn-build").disabled = true; return;
    }
    renderInfo(estimateKm2());
    if (shapes.length) checkSelection();
    else { clearTimeout(checkTimer); checkSeq++; setMerged(null); }
  }
  // drawn shapes: the merged area, and Russia/Belarus (refused when mostly there, else cut off)
  let checkTimer = null, checkSeq = 0;
  function checkSelection() {
    clearTimeout(checkTimer);
    const seq = ++checkSeq;
    checkTimer = setTimeout(async () => {
      try {
        const r = await fetch("/api/area-check", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ polygon: getPolygon(), shapes: getShapes() }) });
        const d = await r.json();
        if (seq !== checkSeq || !getBBox() || dragging) return;   // an edit in progress asks again when done
        if (r.ok && d.merge && d.merge.length && mergeShapes(d.merge)) return;   // asks again for the merged shape
        setMerged(r.ok && shapes.length ? d.outline : null);
        const info = $("area-info");
        if (!r.ok) { info.textContent = d.error || r.statusText; info.className = "hint bad"; $("btn-build").disabled = true; }
        else if (d.blocked) { info.textContent = d.message; info.className = "hint bad blocked"; $("btn-build").disabled = true; }
        else renderInfo(d.area_km2, d.clipped ? " · the part in Russia/Belarus will be left out" : "");
      } catch (e) { /* the build itself checks again */ }
    }, 100);
  }
  ["n", "w", "e", "s"].forEach((k) => $(k).addEventListener("change", () => {
    const v = Object.fromEntries(["n", "w", "e", "s"].map((x) => [x, parseFloat($(x).value)]));
    if (Object.values(v).some(isNaN)) return;
    const b = L.latLngBounds([v.s, v.w], [v.n, v.e]);
    if (current && current.kind === "rect") { current.layer.setLatLngs(rectCorners(b)); saveShapes(true); map.fitBounds(b.pad(0.15)); }
    else addShape("rect", rectCorners(b), true);
  }));

  // drawing mode
  let drawing = false, drawStart = null, drawRect = null;
  function setDrawing(on) {
    if (on) stopPolyDraw();
    drawing = on;
    map.getContainer().classList.toggle("drawing", on);
    on ? map.dragging.disable() : map.dragging.enable();
    if (on) { hideTrash(); $("area-info").textContent = "Drag on the map to draw a rectangle · Esc cancels"; $("area-info").className = "hint"; }
    else syncInputs();
    paintSelMode();
  }
  $("btn-draw").onclick = () => setDrawing(!drawing);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && drawing) { setDrawing(false); if (drawRect) { map.removeLayer(drawRect); drawRect = null; } } });
  map.on("mousedown", (e) => {
    if (!drawing) return;
    drawStart = e.latlng;
    drawRect = L.rectangle(L.latLngBounds(drawStart, drawStart), { color: "#d8261c", weight: 1, dashArray: "4 4", pane: "sel" }).addTo(map);
  });
  map.on("mousemove", (e) => { if (drawing && drawStart && drawRect) drawRect.setBounds(L.latLngBounds(drawStart, e.latlng)); });
  map.on("mouseup", (e) => {
    if (!drawing || !drawStart) return;
    const b = L.latLngBounds(drawStart, e.latlng);
    map.removeLayer(drawRect); drawRect = null; drawStart = null;
    setDrawing(false);
    if (Math.abs(b.getEast() - b.getWest()) < 1e-4 || Math.abs(b.getNorth() - b.getSouth()) < 1e-4) return;
    addShape("rect", rectCorners(b));
  });
  $("btn-view").onclick = () => { stopPolyDraw(); setDrawing(false); addShape("rect", rectCorners(map.getBounds().pad(-0.08))); };

  // polygon drawing: click to add corners; click the first corner, double-click or Enter to finish
  let pdraw = null;
  const POLY_HINT = "Click to add corners · click the first corner, double-click or press Enter to finish · Backspace undoes · Esc cancels";
  function startPolyDraw() {
    setDrawing(false);
    pdraw = {
      pts: [],
      line: L.polyline([], { color: "#d8261c", weight: 2, pane: "sel", interactive: false }).addTo(map),
      guide: L.polyline([], { color: "#d8261c", weight: 1.5, dashArray: "4 4", pane: "sel", interactive: false }).addTo(map),
      dots: L.layerGroup().addTo(map),
    };
    map.doubleClickZoom.disable();
    map.getContainer().classList.add("drawing");
    hideTrash(); paintSelMode();
    $("area-info").textContent = POLY_HINT; $("area-info").className = "hint";
  }
  function stopPolyDraw() {
    if (!pdraw) return;
    map.removeLayer(pdraw.line); map.removeLayer(pdraw.guide); map.removeLayer(pdraw.dots);
    pdraw = null;
    setTimeout(() => map.doubleClickZoom.enable(), 300);
    map.getContainer().classList.remove("drawing");
    syncInputs(); paintSelMode();
  }
  function redrawPoly() {
    pdraw.line.setLatLngs(pdraw.pts);
    pdraw.dots.clearLayers();
    pdraw.pts.forEach((p, i) => L.circleMarker(p, { radius: i === 0 && pdraw.pts.length >= 3 ? 7 : 4, color: "#d8261c",
      weight: 2, fillColor: "#fff", fillOpacity: 1, pane: "sel", interactive: false }).addTo(pdraw.dots));
  }
  function finishPolyDraw() {
    if (!pdraw) return;
    // drop corners closer than ~6 px to the previous one (double-click adds two)
    const pts = [];
    for (const p of pdraw.pts) {
      const last = pts[pts.length - 1];
      if (!last || map.latLngToContainerPoint(last).distanceTo(map.latLngToContainerPoint(p)) > 6) pts.push(p);
    }
    stopPolyDraw();
    if (pts.length >= 3) addShape("poly", pts);
  }
  $("btn-poly").onclick = () => (pdraw ? finishPolyDraw() : startPolyDraw());

  // segmented switch: highlights the tool being used, else the kind of the current selection
  function paintSelMode() {
    const mode = drawing ? "rect" : pdraw ? "poly" : "";
    $("btn-draw").classList.toggle("on", mode === "rect");
    $("btn-poly").classList.toggle("on", mode === "poly");
    $("btn-view").classList.remove("on");
  }

  // ---------------------------------------------------------------- delete a piece of the selection (trash button)
  let trash = null, selChangedAt = 0;
  const TRASH_SVG = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M10 11v6M14 11v6M5 7l1 12a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2l1-12M9 7V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v3"/></svg>';
  function hideTrash() { if (trash) { map.removeLayer(trash); trash = null; } }
  function inRing(ring, ll) {   // ring of [lon, lat]
    let c = false;
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const [xi, yi] = ring[i], [xj, yj] = ring[j];
      if ((yi > ll.lat) !== (yj > ll.lat) && ll.lng < ((xj - xi) * (ll.lat - yi)) / (yj - yi) + xi) c = !c;
    }
    return c;
  }
  // the piece under a point: the topmost drawn shape, else "region"
  function pieceAt(ll) {
    for (const s of [...shapes].reverse()) if (inRing(shapePts(s).map((p) => [p.lng, p.lat]), ll)) return s;
    if (region && region.data.polygon.some((p) => inRing(p[0], ll) && !p.slice(1).some((h) => inRing(h, ll)))) return "region";
    return null;
  }
  function removeRegion() {
    clearRegion(); store.set("region", null);
    syncInputs(); paintSelMode();
  }
  $("btn-reset").onclick = clearSelection;
  function deletePiece(piece) {
    hideTrash();
    if (piece === "region") removeRegion(); else removeShape(piece);
  }
  function clearSelection() {
    regionToken++; pendingIds = null; clearTimeout(pendingTimer);    // drop boundary loads on their way
    hideTrash(); [...shapes].forEach(removeShape); clearRegion();
    store.set("region", null);
    syncInputs(); paintSelMode();
  }
  map.on("click", (e) => {
    if (drawing || pdraw || Date.now() - selChangedAt < 400) return;
    hideTrash();
    const piece = pieceAt(e.latlng);
    if (!piece) return;
    trash = L.marker(e.latlng, {
      icon: L.divIcon({ className: "trash-btn", html: TRASH_SVG, iconSize: [30, 30], iconAnchor: [-8, 15] }),
      zIndexOffset: 2000, keyboard: true,
      title: piece === "region" ? "Remove the country/region areas" : `Delete this ${piece.kind === "rect" ? "rectangle" : "polygon"}`,
    }).addTo(map);
    trash.piece = piece;
    trash.on("click", () => deletePiece(piece));
  });
  map.on("dragstart zoomstart", hideTrash);
  document.addEventListener("keydown", (e) => {
    if (trash && (e.key === "Delete" || e.key === "Backspace") && !e.target.matches("input, select, textarea")) { e.preventDefault(); deletePiece(trash.piece); }
  });
  map.on("click", (e) => {
    if (!pdraw) return;
    const pts = pdraw.pts;
    if (pts.length >= 3 && map.latLngToContainerPoint(pts[0]).distanceTo(e.containerPoint) < 10) return finishPolyDraw();
    pts.push(e.latlng);
    redrawPoly();
  });
  map.on("dblclick", () => { if (pdraw) finishPolyDraw(); });
  map.on("mousemove", (e) => { if (pdraw && pdraw.pts.length) pdraw.guide.setLatLngs([pdraw.pts[pdraw.pts.length - 1], e.latlng, ...(pdraw.pts.length >= 2 ? [pdraw.pts[0]] : [])]); });
  document.addEventListener("keydown", (e) => {
    if (!pdraw || e.target.matches("input, select, textarea")) return;
    if (e.key === "Escape") stopPolyDraw();
    else if (e.key === "Enter") { e.preventDefault(); finishPolyDraw(); }
    else if (e.key === "Backspace") { e.preventDefault(); pdraw.pts.pop(); redrawPoly(); pdraw.guide.setLatLngs([]); }
  });

  // ---------------------------------------------------------------- place search
  // Suggestions while typing come from Photon (made for search-as-you-type; the public Nominatim
  // service forbids autocomplete). Go / Enter runs a full Nominatim search.
  const ul = $("search-results"), searchBox = $("search");
  let active = -1;
  // Crimea is Ukrainian territory: use the region's name in Ukrainian law
  const fixName = (t) => String(t).replace(/(^|[^\w])(?<!Autonomous )Republic of Crimea/g, "$1Autonomous Republic of Crimea");
  // places in Russia and Belarus are not suggested (disabled because of the war against Ukraine);
  // Crimea and Sevastopol are Ukraine whatever the data source says
  const isBlockedCountry = (cc, state) =>
    ["ru", "by"].includes((cc || "").toLowerCase()) && !/crimea|sevastopol/i.test(state || "");
  function renderResults(list) {
    list = list.map((p) => ({ ...p, name: fixName(p.name) }));
    ul.innerHTML = ""; active = -1;
    if (!list.length) { ul.innerHTML = '<li class="empty">No results</li>'; ul.hidden = false; return; }
    for (const p of list) {
      const li = document.createElement("li");
      li.innerHTML = `<span class="nm">${esc(p.name)} <span class="kind">${esc(p.kind)}</span></span>`;
      li.onclick = () => {
        if (p.bbox) { const [s, n, w, e] = p.bbox; map.fitBounds([[s, w], [n, e]], { maxZoom: 14 }); }
        else map.setView(p.at, 15);
        ul.hidden = true;
      };
      if (p.osm) {   // areas with a boundary polygon can become the map area
        const b = document.createElement("button");
        b.type = "button"; b.className = "small secondary"; b.textContent = "Add area";
        b.title = "Add this boundary to the map area";
        b.onclick = (ev) => {
          ev.stopPropagation(); ul.hidden = true;
          stopPolyDraw(); setDrawing(false);
          if (!addArea(p.osm)) map.fitBounds(region.layer.getBounds().pad(0.1));   // already selected
        };
        li.appendChild(b);
      }
      ul.appendChild(li);
    }
    ul.hidden = false;
  }
  const isArea = (type, cls) => type === "R" || (type === "W" && ["boundary", "place", "landuse"].includes(cls));

  let suggestTimer = null, suggestCtl = null;
  searchBox.addEventListener("input", () => {
    clearTimeout(suggestTimer);
    if (suggestCtl) suggestCtl.abort();
    const q = searchBox.value.trim();
    if (q.length < 3) { ul.hidden = true; return; }
    suggestTimer = setTimeout(async () => {
      suggestCtl = new AbortController();
      const c = map.getCenter();
      try {
        const r = await fetch(`https://photon.komoot.io/api/?limit=10&lang=en&osm_tag=!highway&osm_tag=!building&lat=${c.lat.toFixed(3)}&lon=${c.lng.toFixed(3)}` +
          `&q=${encodeURIComponent(q)}`, { signal: suggestCtl.signal });
        const d = await r.json();
        if (searchBox.value.trim() !== q) return;
        const seen = new Set();
        renderResults(d.features.map((f) => {
          const p = f.properties, ex = p.extent;
          const where = [p.city !== p.name && p.city, p.state, p.country].filter(Boolean).join(", ");
          return {
            name: where ? `${p.name}, ${where}` : p.name,
            kind: (p.osm_value || p.type || "").replace(/_/g, " "),
            bbox: ex ? [ex[3], ex[1], ex[0], ex[2]] : null,
            at: [f.geometry.coordinates[1], f.geometry.coordinates[0]],
            osm: isArea(p.osm_type, p.osm_key) ? p.osm_type + p.osm_id : null,
            blocked: isBlockedCountry(p.countrycode, p.state),
          };
        }).filter((x) => !x.blocked).filter((x) => { const k = x.name + "|" + x.kind; return !seen.has(k) && seen.add(k); }).slice(0, 7));
      } catch (e) { if (e.name !== "AbortError") console.warn("suggest", e); }
    }, 250);
  });
  // arrow keys + Enter pick a suggestion, Escape closes the list
  searchBox.addEventListener("keydown", (ev) => {
    const items = [...ul.querySelectorAll("li:not(.empty)")];
    if (ul.hidden || !items.length) return;
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      active = (active + (ev.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
      items.forEach((li, i) => li.classList.toggle("active", i === active));
    } else if (ev.key === "Enter" && active >= 0) { ev.preventDefault(); items[active].click(); }
    else if (ev.key === "Escape") ul.hidden = true;
  });
  document.addEventListener("click", (ev) => { if (!ev.target.closest(".search-row, #search-results")) ul.hidden = true; });

  $("search-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    clearTimeout(suggestTimer); if (suggestCtl) suggestCtl.abort();
    const q = searchBox.value.trim();
    if (!q) { ul.hidden = true; return; }
    ul.innerHTML = "<li class=\"empty\">Searching…</li>"; ul.hidden = false;
    try {
      const r = await fetch(`https://nominatim.openstreetmap.org/search?format=jsonv2&addressdetails=1&limit=10&q=${encodeURIComponent(q)}`);
      const res = (await r.json()).filter((p) => !isBlockedCountry(p.address?.country_code, p.address?.state)).slice(0, 8);
      renderResults(res.map((p) => {
        const [s, n, w, e] = p.boundingbox.map(Number);
        return { name: p.display_name, kind: p.addresstype || p.type || "", bbox: [s, n, w, e],
          osm: isArea(p.osm_type[0].toUpperCase(), p.category) ? p.osm_type[0].toUpperCase() + p.osm_id : null };
      }));
    } catch (err) { ul.innerHTML = `<li class="empty">Search failed: ${esc(String(err))}</li>`; }
  });

  // ---------------------------------------------------------------- options persistence
  const optIds = ["name", "contours", "contour_step", "hillshade", "routing", "source", "family_id", "unicode"];
  const saved = store.get("opts", {});
  if (saved.family_id === "4321") { delete saved.family_id; store.set("opts", saved); } // the old fixed default
  if (!store.get("unicode_off_v1", false)) {        // Unicode used to be on by default; Edge MTB hides such maps
    delete saved.unicode; store.set("opts", saved); store.set("unicode_off_v1", true);
  }
  for (const id of optIds) {
    const el = $(id);
    if (saved[id] !== undefined) el.type === "checkbox" ? (el.checked = saved[id]) : (el.value = saved[id]);
    el.addEventListener("change", () => {
      const o = store.get("opts", {}); o[id] = el.type === "checkbox" ? el.checked : el.value; store.set("opts", o);
    });
  }

  // ---------------------------------------------------------------- build
  $("btn-build").onclick = async () => {
    const bb = getBBox();
    if (!bb) return;
    const body = {
      bbox: [bb.w, bb.s, bb.e, bb.n],
      polygon: getPolygon(),
      shapes: getShapes(),
      region_name: region ? region.data.name : null,
      region_osm: region ? region.data.osm : null,
      buffer_km: region ? region.data.buffer_km : null,
      name: $("name").value.trim() || "OSM Mapy",
      contours: $("contours").checked,
      contour_step: parseInt($("contour_step").value, 10),
      hillshade: $("hillshade").checked,
      routing: $("routing").checked,
      source: $("source").value,
      family_id: parseInt($("family_id").value, 10) || null,
      pois: [...document.querySelectorAll("#pois input:checked")].map((i) => i.value),
      unicode: $("unicode").checked,
    };
    $("btn-build").disabled = true;
    $("build-msg").textContent = "Submitting…";
    try {
      const r = await fetch("/api/jobs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const d = await r.json();
      if (!r.ok) throw apiError(d, r);
      $("build-msg").textContent = "Build started – progress below.";
      openLogs.add(d.id);
      refreshJobs();
    } catch (err) {
      $("build-msg").textContent = err.blocked ? err.message : "Error: " + err.message;
      $("build-msg").classList.toggle("blocked", !!err.blocked);
    } finally { syncInputs(); }
  };

  // ---------------------------------------------------------------- jobs list
  const openLogs = new Set();
  const jobRects = {};
  const fmtSize = (b) => b > 1e6 ? (b / 1e6).toFixed(1) + " MB" : (b / 1e3).toFixed(0) + " kB";
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  async function refreshJobs() {
    let jobs;
    try { jobs = await (await fetch("/api/jobs")).json(); } catch { return; }
    const ul = $("jobs");
    const details = await Promise.all(jobs.map((j) => openLogs.has(j.id) ? fetch(`/api/jobs/${j.id}`).then((r) => r.json()).catch(() => j) : j));
    // preserve log scroll positions
    const scroll = {};
    ul.querySelectorAll("pre[data-id]").forEach((p) => { scroll[p.dataset.id] = p.scrollTop + p.clientHeight >= p.scrollHeight - 4 ? -1 : p.scrollTop; });
    ul.innerHTML = details.length ? "" : '<li class="hint">No builds yet.</li>';
    for (const j of details) {
      const li = document.createElement("li");
      li.className = "job";
      li.onmouseenter = () => dimOutside(j);
      li.onmouseleave = () => dimOutside(null);
      const p = j.params, when = new Date(j.created * 1000).toLocaleString();
      const files = (j.files || []).map((f) =>
        `<a href="/api/jobs/${j.id}/files/${encodeURIComponent(f.name)}"><button class="small">⬇ ${f.kind === "typ" ? "TYP" : "gmapsupp.img"} (${fmtSize(f.size)})</button></a>`).join("");
      const active = j.status === "running" || j.status === "queued";
      li.innerHTML = `
        <div class="top"><span class="title" title="Show on map">${esc(p.name)}</span><span class="badge ${j.status}">${j.status}</span></div>
        <div class="meta">${when} · ${p.region_name ? `${esc(p.region_name.split(",")[0])} +${p.buffer_km} km${p.shapes && p.shapes.length ? ` + ${p.shapes.length} drawn` : ""} · ` : ""}${Math.round(j.area_km2).toLocaleString()} km²${p.contours ? ` · contours ${p.contour_step} m` : ""}${p.hillshade ? " · DEM" : ""}${p.pois ? ` · POIs: ${p.pois.length ? p.pois.join(", ") : "none"}` : ""}</div>
        ${active || j.status === "failed" || j.status === "cancelled" ? stageBar(j) : ""}
        ${active ? `<div class="meta">${esc(j.stage || "waiting…")}</div>` : ""}
        ${j.error && j.status === "failed" ? `<div class="error">${esc(j.error)}</div>` : ""}
        <div class="actions">${files}
          <button class="small secondary" data-act="log">${openLogs.has(j.id) ? "Hide log" : "Log"}</button>
          <button class="small secondary" data-act="reuse">Reuse area</button>
          ${active ? "" : `<button class="small secondary" data-act="restart" title="Build it again with the same area and settings">${j.status === "done" ? "Rebuild" : "Restart"}</button>`}
          ${active ? '<button class="small danger" data-act="cancel">Cancel</button>' : '<button class="small danger" data-act="delete">Delete</button>'}
        </div>
        ${openLogs.has(j.id) && j.log ? `<pre data-id="${j.id}">${esc(j.log.join("\n"))}</pre>` : ""}`;
      li.querySelector(".title").onclick = () => showJob(j, true);
      li.querySelector('[data-act="log"]').onclick = () => { openLogs.has(j.id) ? openLogs.delete(j.id) : openLogs.add(j.id); refreshJobs(); };
      li.querySelector('[data-act="reuse"]').onclick = () => {
        // replaces the current selection with the build's areas and shapes
        stopPolyDraw(); setDrawing(false); clearSelection();
        if (p.region_osm) { resetNeighbours(); loadRegion(p.region_osm, p.buffer_km ?? 0, true); }
        if (p.shapes && p.shapes.length) p.shapes.forEach((sh) => addShape(sh.kind, sh.ring.map(([x, y]) => [y, x])));
        else if (!p.region_osm && p.polygon && typeof p.polygon[0][0] === "number") addShape("poly", p.polygon.map(([x, y]) => [y, x]));
        else if (!p.region_osm) { const [w, s, e, n] = p.bbox; addShape("rect", rectCorners(L.latLngBounds([s, w], [n, e]))); }
        if (!p.region_osm) map.fitBounds(L.latLngBounds([[p.bbox[1], p.bbox[0]], [p.bbox[3], p.bbox[2]]]).pad(0.15));
        $("name").value = p.name;
      };
      const rs = li.querySelector('[data-act="restart"]');
      if (rs) rs.onclick = () => {
        if (j.status === "done" && !confirm(`Rebuild "${p.name}"? Its current map files are replaced.`)) return;
        rs.disabled = true;
        openLogs.add(j.id);
        fetch(`/api/jobs/${j.id}/restart`, { method: "POST" }).then(refreshJobs);
      };
      const c = li.querySelector('[data-act="cancel"]');
      if (c) c.onclick = () => fetch(`/api/jobs/${j.id}/cancel`, { method: "POST" }).then(refreshJobs);
      const d = li.querySelector('[data-act="delete"]');
      if (d) d.onclick = () => { if (confirm(`Delete build "${p.name}" and its files?`)) fetch(`/api/jobs/${j.id}`, { method: "DELETE" }).then(refreshJobs); };
      ul.appendChild(li);
      const pre = li.querySelector("pre");
      if (pre) pre.scrollTop = scroll[j.id] === undefined || scroll[j.id] === -1 ? pre.scrollHeight : scroll[j.id];
      showJob(j, false);
    }
    // drop rectangles of deleted jobs
    for (const id of Object.keys(jobRects)) if (!jobs.find((j) => j.id === id)) { map.removeLayer(jobRects[id]); delete jobRects[id]; }
    const anyActive = jobs.some((j) => j.status === "running" || j.status === "queued");
    clearTimeout(refreshJobs.t);
    refreshJobs.t = setTimeout(refreshJobs, anyActive ? 2000 : 15000);
  }
  // build progress split into its steps; download and render fill up, the others show stripes
  const STEPS = [["download", "Download"], ["crop", "Crop"], ["elevation", "Elevation"], ["split", "Split"], ["render", "Render"]];
  const STEP_RANGE = { download: [0.02, 0.23], render: [0.55, 0.95] };
  function stageBar(j) {
    const p = j.params, reached = j.steps || [], at = STEPS.findIndex(([k]) => k === j.step);
    if (at < 0 && j.status !== "queued" && j.status !== "running") return "";   // builds from before steps were recorded
    const cells = STEPS.map(([k, label], i) => {
      if (k === "elevation" && !p.contours && !p.hillshade) return "";
      let state = "pending", fill = 0;
      if (j.status !== "queued" && at >= 0) {
        if (i < at) state = reached.includes(k) ? "done" : "skipped";
        else if (i === at) state = j.status === "failed" ? "failed" : j.status === "cancelled" ? "stopped" : "active";
      }
      const r = STEP_RANGE[k];
      if (state === "done" || state === "failed" || state === "stopped") fill = 100;
      else if (state === "active" && r) fill = Math.max(4, Math.min(100, ((j.progress - r[0]) / (r[1] - r[0])) * 100));
      const indet = state === "active" && (!r || j.progress - r[0] < 0.005);   // no progress reported yet
      const tip = state === "skipped" ? `${label}: not needed` : state === "failed" ? `${label}: failed here` : label;
      return `<div class="st ${state}${indet ? " indet" : ""}" title="${tip}"><div class="track"><div style="width:${indet ? 100 : Math.round(fill)}%"></div></div><span>${label}</span></div>`;
    }).join("");
    return `<div class="stages">${cells}</div>`;
  }
  // hovering a build dims everything outside its area
  let dimLayer = null;
  if (!map.getPane("dim")) { map.createPane("dim").style.zIndex = 580; map.getPane("dim").style.pointerEvents = "none"; }
  function dimOutside(j) {
    if (dimLayer) { map.removeLayer(dimLayer); dimLayer = null; }
    if (!j) return;
    const world = [[-89, -1e3], [89, -1e3], [89, 1e3], [-89, 1e3]];
    let holes;
    if (j.params.polygon) {
      const ll = toLatLngs(j.params.polygon);
      holes = typeof ll[0][0] === "number" ? [ll] : ll.map((poly) => poly[0]);   // outer rings only
    } else {
      const [w, s, e, n] = j.params.bbox;
      holes = [[[s, w], [n, w], [n, e], [s, e]]];
    }
    dimLayer = L.polygon([world, ...holes], { pane: "dim", stroke: false, fillColor: "#1d1d1f", fillOpacity: 0.35,
      interactive: false }).addTo(map);
  }
  function showJob(j, fit) {
    const [w, s, e, n] = j.params.bbox;
    if (!jobRects[j.id]) {
      const o = { color: "#3f8f3a", weight: 1.5, fill: false, dashArray: "2 5", interactive: false, pane: "sel" };
      jobRects[j.id] = (j.params.polygon
        ? L.polygon(toLatLngs(j.params.polygon), o)
        : L.rectangle([[s, w], [n, e]], o)).addTo(map);
    }
    if (fit) map.fitBounds(jobRects[j.id].getBounds().pad(0.15));
  }

  // ---------------------------------------------------------------- tool status
  function renderPois() {
    const fs = $("pois");
    if (fs.querySelector("input") || !status.poi_categories) return;
    const saved = store.get("pois", null);
    // the defaults the saved choice was made under: a category added later, or whose default changed
    // since, starts at its (new) default
    const was = store.get("pois_defaults", null);
    for (const c of status.poi_categories) {
      const lab = document.createElement("label");
      lab.className = "check";
      const checked = saved && was && was[c.key] === c.default ? saved.includes(c.key) : c.default;
      lab.innerHTML = `<input type="checkbox" value="${c.key}" ${checked ? "checked" : ""}> <span class="poi-icon" data-poi="${c.key}"></span> ${c.label}`;
      fs.appendChild(lab);
    }
    store.set("pois_defaults", Object.fromEntries(status.poi_categories.map((c) => [c.key, c.default])));
    store.set("pois", [...fs.querySelectorAll("input:checked")].map((i) => i.value));
    fs.addEventListener("change", () => {
      store.set("pois", [...fs.querySelectorAll("input:checked")].map((i) => i.value));
      window.dispatchEvent(new Event("cgm:pois"));
    });
    window.dispatchEvent(new Event("cgm:pois"));
  }
  window.cgm.selectedPois = () => [...document.querySelectorAll("#pois input:checked")].map((i) => i.value);

  async function loadStatus() {
    try {
      status = await (await fetch("/api/status")).json();
      renderPois();
      const v = status.app || {};
      if (v.version) {
        $("app-version").textContent = `v${v.version}` + (v.commit ? ` · ${v.commit}` : "") + (v.date ? ` (${v.date})` : "");
        $("app-version").title = v.commit ? `Git commit ${v.commit}` : "";
        $("app-tools").textContent = [v.mkgmap && `mkgmap ${v.mkgmap}`, v.splitter && `splitter ${v.splitter}`]
          .filter(Boolean).join(" · ") || "not installed";
      }
      const missing = [];
      if (!status.java) missing.push("Java");
      if (!status.mkgmap) missing.push("mkgmap");
      if (!status.splitter) missing.push("splitter");
      if (!status.pyhgtmap) missing.push("pyhgtmap (contours)");
      if (missing.length) {
        $("tool-warning").hidden = false;
        $("tool-warning").innerHTML = `Missing: ${missing.join(", ")}. Run <code>./scripts/setup.sh</code> and restart the server.`;
      }
    } catch { /* server down */ }
    syncInputs();
  }

  // ---------------------------------------------------------------- init
  paintOverlap();
  let savedShapes = store.get("shapes", null);
  if (!savedShapes) {   // older versions kept one rectangle or one polygon
    const sp = store.get("poly", null), bb = store.get("bbox", null);
    savedShapes = sp && sp.length >= 3 ? [{ kind: "poly", pts: sp }]
      : bb ? [{ kind: "rect", pts: rectCorners(L.latLngBounds([bb.s, bb.w], [bb.n, bb.e])).map((q) => [q.lat, q.lng]) }] : [];
    store.set("poly", null); store.set("bbox", null);
  }
  savedShapes.forEach((sh) => addShape(sh.kind, sh.pts));
  current = null;
  const savedRegion = store.get("region", null);
  if (savedRegion) loadRegion(savedRegion.osm, savedRegion.buffer, false);
  syncInputs();
  loadStatus();
  refreshJobs();
})();
