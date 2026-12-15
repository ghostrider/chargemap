"use strict";

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const CONNECTORS = {
  IEC_62196_T2: "Typ 2", IEC_62196_T2_COMBO: "CCS", CHADEMO: "CHAdeMO", DOMESTIC_F: "Schuko", DOMESTIC_E: "Typ E",
  IEC_62196_T1: "Typ 1", IEC_62196_T1_COMBO: "CCS1", TESLA_S: "Tesla", GBT_DC: "GB/T",
};
const STATUS = {
  AVAILABLE: "frei", CHARGING: "belegt", BLOCKED: "blockiert", RESERVED: "reserviert",
  OUTOFORDER: "defekt", INOPERATIVE: "ausser Betrieb", PLANNED: "geplant", UNKNOWN: "unbekannt",
};

const store = {
  get(k, d) { try { const v = localStorage.getItem("lp:" + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem("lp:" + k, JSON.stringify(v)); } catch { /* ignore */ } },
};

// Standard: Utrecht (NDW-Daten sind ohne Konfiguration verfügbar)
let center = store.get("center", { lat: 52.0907, lon: 5.1214 });
let data = [];
let selectedId = null;
const markers = new Map();

const map = L.map("map", { zoomControl: true }).setView([center.lat, center.lon], 13);
L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
}).addTo(map);
const layer = L.layerGroup().addTo(map);
new ResizeObserver(() => map.invalidateSize()).observe($("map"));
const circle = L.circle([center.lat, center.lon], { radius: 5000, color: "#0b7a5a", weight: 1.5, fillOpacity: 0.04 }).addTo(map);
const centerMarker = L.circleMarker([center.lat, center.lon], { radius: 6, color: "#fff", weight: 2, fillColor: "#16181d", fillOpacity: 1 }).addTo(map);

// ---------------------------------------------------------------- Formatierung
function money(v, cur = "EUR", digits = 2) {
  if (v == null) return "–";
  try { return new Intl.NumberFormat("de-DE", { style: "currency", currency: cur || "EUR", minimumFractionDigits: digits, maximumFractionDigits: digits }).format(v); }
  catch { return v.toFixed(digits) + " " + (cur || ""); }
}
const num = (v, d = 2) => (v == null ? "–" : v.toLocaleString("de-DE", { minimumFractionDigits: d, maximumFractionDigits: d }));
const isFree = (s) => s.min_kwh_price === 0 && (s.min_estimate ?? 0) === 0;
const median = (a) => { if (!a.length) return null; const s = [...a].sort((x, y) => x - y); const m = s.length >> 1; return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2; };

function colorFor(v, lo, hi) {
  if (v == null) return null;
  const t = hi > lo ? Math.min(1, Math.max(0, (v - lo) / (hi - lo))) : 0.5;
  const stops = [[26, 152, 80], [242, 176, 30], [215, 48, 39]];
  const seg = t < 0.5 ? 0 : 1, f = t < 0.5 ? t * 2 : (t - 0.5) * 2;
  const c = stops[seg].map((x, i) => Math.round(x + (stops[seg + 1][i] - x) * f));
  return `rgb(${c.join(",")})`;
}

// ---------------------------------------------------------------- Parameter
function params() {
  return {
    radius: +$("radius").value, ptype: $("ptype").value, connector: $("connector").value,
    minkw: +$("minkw").value, sort: $("sort").value, kwh: +$("kwh").value || 30,
    carkw: +$("carkw").value || 150, onlyPriced: $("onlyPriced").checked,
    useRadius: $("useRadius").checked, providers: selectedProviders(),
  };
}
function restoreParams() {
  const p = store.get("params", null);
  if (!p) return;
  $("radius").value = p.radius ?? 5; $("ptype").value = p.ptype ?? ""; $("connector").value = p.connector ?? "";
  $("minkw").value = p.minkw ?? 0; $("sort").value = p.sort ?? "price"; $("kwh").value = p.kwh ?? 30;
  $("carkw").value = p.carkw ?? 150; $("onlyPriced").checked = p.onlyPriced ?? true;
  $("useRadius").checked = p.useRadius ?? true;
  savedProviders = p.providers ?? null;
}

// ---------------------------------------------------------------- Anbieter-Filter (Mehrfachauswahl)
let savedProviders = null;   // gespeicherte Auswahl, bis die Liste aus index.json aufgebaut ist
const provChecks = () => [...document.querySelectorAll("#provList input")];
// null = alle Anbieter (auch neue, die später dazukommen), sonst Array der gewählten IDs
function selectedProviders() {
  const boxes = provChecks();
  if (!boxes.length) return savedProviders;
  const on = boxes.filter((b) => b.checked).map((b) => b.value);
  return on.length === boxes.length ? null : on;
}
const providerLabel = (id) => (index?.providers || []).find((x) => x.id === id)?.label || id;
function updateProvSummary() {
  const sel = selectedProviders();
  $("provSummary").textContent = sel == null ? "alle" : sel.length ? sel.map(providerLabel).join(", ") : "keine";
}
function buildProviderList() {
  const provs = index.providers || [];
  $("provBox").hidden = !provs.length;
  const list = $("provList"); list.innerHTML = "";
  provs.forEach((pv) => {
    const lab = document.createElement("label"); lab.className = "opt";
    lab.innerHTML = `<input type="checkbox" value="${esc(pv.id)}"> <span>${esc(pv.label)}</span><small>${pv.stations.toLocaleString("de-DE")}</small>`;
    lab.querySelector("input").checked = savedProviders == null || savedProviders.includes(pv.id);
    list.append(lab);
  });
  updateProvSummary();
}
function onProvChange() { updateProvSummary(); scheduleLoad(); }
$("provList").addEventListener("change", onProvChange);
$("provAll").addEventListener("click", () => { provChecks().forEach((b) => (b.checked = true)); onProvChange(); });
$("provNone").addEventListener("click", () => { provChecks().forEach((b) => (b.checked = false)); onProvChange(); });
document.addEventListener("click", (ev) => { if (!$("provBox").contains(ev.target)) $("provBox").open = false; });

// ---------------------------------------------------------------- Daten (statische JSON-Kacheln)
const DATA = "data/";
const MAX_SHOWN = 1000;   // mehr Marker/Karten machen die Seite träge
let index = null;
const tileCache = new Map();   // tile-id -> Promise<tile|null>
const histCache = new Map();

async function getIndex() {
  if (!index) index = await (await fetch(DATA + "index.json", { cache: "no-cache" })).json();
  return index;
}
function getTile(id) {
  if (!tileCache.has(id)) {
    tileCache.set(id, fetch(`${DATA}tiles/${id}.json?v=${encodeURIComponent(index.generated_at)}`)
      .then((r) => (r.ok ? r.json() : null)).catch(() => null));
  }
  return tileCache.get(id);
}
function tilesFor(lat, lon, km) {
  const d = index.tile_deg;
  const dlat = km / 111.32, dlon = km / (111.32 * Math.max(Math.cos(lat * Math.PI / 180), 0.01));
  const ids = [];
  for (let y = Math.floor((lat - dlat) / d); y <= Math.floor((lat + dlat) / d); y++)
    for (let x = Math.floor((lon - dlon) / d); x <= Math.floor((lon + dlon) / d); x++)
      if (index.tiles[`${y}_${x}`]) ids.push(`${y}_${x}`);
  return ids;
}
function distKm(lat1, lon1, lat2, lon2) {
  const r = 6371.0088, rad = Math.PI / 180;
  const a = Math.sin((lat2 - lat1) * rad / 2) ** 2 + Math.cos(lat1 * rad) * Math.cos(lat2 * rad) * Math.sin((lon2 - lon1) * rad / 2) ** 2;
  return 2 * r * Math.asin(Math.sqrt(a));
}
// Grobe Kosten für einen Ladevorgang (ohne Step-Sizes und Blockiergebühr)
function estimate(t, kwh, kw) {
  if (!t || (t.energy_per_kwh == null && t.time_per_min == null && t.flat_per_session == null)) return null;
  let cost = (t.flat_per_session || 0) + (t.energy_per_kwh || 0) * kwh;
  if (t.time_per_min) { if (!kw) return null; cost += t.time_per_min * (kwh / kw) * 60; }
  return Math.round(cost * 100) / 100;
}

function buildStation(raw, tariffs, dist, p) {
  const points = [];
  for (const pt of raw.p || []) {
    if (p.minkw && (pt.kw || 0) < p.minkw) continue;
    if (p.ptype && pt.pt !== p.ptype) continue;
    if (p.connector && !(pt.c || []).some((c) => c.std === p.connector)) continue;
    const connectors = (pt.c || []).map((c) => {
      const t = c.t ? { ...tariffs[c.t], key: c.t } : null;
      const effKw = Math.min(c.kw || pt.kw || p.carkw, p.carkw);
      return { standard: c.std, power_kw: c.kw, power_type: c.pt, tariff: t && tariffs[c.t] ? t : null, estimate: estimate(t, p.kwh, effKw) };
    });
    points.push({ evse_id: pt.id, status: pt.s, max_power_kw: pt.kw, power_type: pt.pt, connectors });
  }
  if (!points.length) return null;
  const priced = points.flatMap((x) => x.connectors).filter((c) => c.tariff);
  if (p.onlyPriced && !priced.length) return null;
  const kwhP = priced.map((c) => c.tariff.energy_per_kwh).filter((v) => v != null);
  const est = priced.map((c) => c.estimate).filter((v) => v != null);
  return {
    id: raw.id, name: raw.name, address: raw.addr, city: raw.city, lat: raw.lat, lon: raw.lon,
    operator: raw.op, source: providerLabel(raw.prov || raw.src), distance_km: dist, points,
    max_power_kw: Math.max(0, ...points.map((x) => x.max_power_kw || 0)) || null,
    n_points: points.length, n_available: points.filter((x) => x.status === "AVAILABLE").length,
    min_kwh_price: kwhP.length ? Math.min(...kwhP) : null, max_kwh_price: kwhP.length ? Math.max(...kwhP) : null,
    min_estimate: est.length ? Math.min(...est) : null,
    currency: priced.find((c) => c.tariff.currency)?.tariff.currency || null,
    tile: tile_of(raw.lat, raw.lon),
  };
}
const tile_of = (lat, lon) => `${Math.floor(lat / index.tile_deg)}_${Math.floor(lon / index.tile_deg)}`;

let loadTimer = null, loadSeq = 0;
function scheduleLoad() { clearTimeout(loadTimer); loadTimer = setTimeout(load, 200); }

let lastFit = "";
async function load() {
  const p = params();
  // Klick in die Karte verschiebt nur; Radiusänderung, Umkreis-Schalter oder Anbieterwahl (ohne Umkreis) zoomt
  const fitKey = p.useRadius ? String(p.radius) : "all:" + JSON.stringify(p.providers);
  const fitNeeded = fitKey !== lastFit;
  store.set("params", p); store.set("center", center);
  $("radiusOut").textContent = p.radius + " km";
  $("radius").disabled = !p.useRadius; $("radiusOut").classList.toggle("off", !p.useRadius);
  circle.setLatLng([center.lat, center.lon]).setRadius(p.radius * 1000);
  if (p.useRadius) circle.addTo(map); else circle.remove();
  centerMarker.setLatLng([center.lat, center.lon]);
  if (fitNeeded && p.useRadius) { lastFit = fitKey; map.fitBounds(circle.getBounds(), { padding: [20, 20] }); }
  const seq = ++loadSeq;
  $("summary").innerHTML = '<div class="msg">Lade Preise …</div>';
  try {
    await getIndex();
    if (!provChecks().length && index.providers) { buildProviderList(); }
    const provSet = p.providers == null ? null : new Set(p.providers);
    let ids;
    if (p.useRadius) ids = tilesFor(center.lat, center.lon, p.radius);
    else if (provSet && index.providers) {   // ohne Umkreis nur die Kacheln der gewählten Anbieter laden
      ids = [...new Set(index.providers.filter((x) => provSet.has(x.id)).flatMap((x) => x.tiles))];
    } else ids = Object.keys(index.tiles);
    if (!p.useRadius && ids.length > 20) $("summary").innerHTML = `<div class="msg">Lade ${ids.length} Kacheln …</div>`;
    const tiles = await Promise.all(ids.map(getTile));
    if (seq !== loadSeq) return;
    const out = [];
    for (const tile of tiles) {
      if (!tile) continue;
      for (const raw of tile.stations) {
        if (provSet && !provSet.has(raw.prov || raw.src)) continue;
        const d = distKm(center.lat, center.lon, raw.lat, raw.lon);
        if (p.useRadius && d > p.radius) continue;
        const s = buildStation(raw, tile.tariffs, d, p);
        if (s) out.push(s);
      }
    }
    data = out;
    render(p, false);
    if (fitNeeded && !p.useRadius) {   // ohne Umkreis: auf die angezeigten Stationen zoomen
      lastFit = fitKey;
      const pts = data.slice(0, MAX_SHOWN).map((s) => [s.lat, s.lon]);
      if (pts.length) map.fitBounds(L.latLngBounds(pts), { padding: [30, 30], maxZoom: 14 });
    }
  } catch (e) {
    $("summary").innerHTML = `<div class="msg">Fehler beim Laden der Daten: ${esc(e.message)}</div>`;
  }
}

// ---------------------------------------------------------------- Darstellung
function sortData(p) {
  const key = p.sort === "estimate" ? "min_estimate" : p.sort === "price" ? "min_kwh_price" : "distance_km";
  data.sort((a, b) => {
    const x = a[key], y = b[key];
    if (x == null && y == null) return a.distance_km - b.distance_km;
    if (x == null) return 1; if (y == null) return -1;
    return x - y || a.distance_km - b.distance_km;
  });
}

function render(p, truncated) {
  sortData(p);
  const metric = p.sort === "estimate" ? "min_estimate" : "min_kwh_price";
  const shown = data.slice(0, MAX_SHOWN);
  const range = (arr, key) => arr.reduce(([lo, hi], x) => (x[key] == null ? [lo, hi] : [Math.min(lo, x[key]), Math.max(hi, x[key])]), [Infinity, -Infinity]);
  const [lo, hi] = range(shown, metric);
  const [plo, phi] = range(shown, "min_kwh_price");
  const vals = shown.filter((x) => x[metric] != null);

  // Kennzahlen
  const acPrices = [], dcPrices = [];
  data.forEach((s) => s.points.forEach((pt) => pt.connectors.forEach((c) => {
    const v = c.tariff?.energy_per_kwh; if (v == null) return;
    (pt.power_type === "DC" ? dcPrices : acPrices).push(v);
  })));
  const cur = data.find((s) => s.currency)?.currency || "EUR";
  const cheapest = data.reduce((best, x) => (x.min_kwh_price != null && (!best || x.min_kwh_price < best.min_kwh_price) ? x : best), null);
  const sortLabel = { price: "günstigsten", estimate: "günstigsten", distance: "nächsten" }[p.sort];
  const where = p.useRadius ? "im Umkreis" : "insgesamt";
  const capMsg = data.length > MAX_SHOWN
    ? `<div class="msg cap">${data.length.toLocaleString("de-DE")} Stationen ${where} – angezeigt werden die ${MAX_SHOWN.toLocaleString("de-DE")} ${sortLabel}. ${p.useRadius ? "Umkreis verkleinern" : "Umkreis einschalten"} oder Filter setzen, um alle zu sehen. Die Kennzahlen gelten für alle.</div>`
    : "";
  const emptyMsg = p.providers?.length === 0 ? "Kein Anbieter ausgewählt."
    : p.useRadius ? "Keine Stationen im Umkreis gefunden. Radius vergrössern oder Filter lockern."
    : "Keine Stationen gefunden. Filter lockern.";
  $("summary").innerHTML = data.length ? `
    <div class="kpi">Stationen<b>${data.length.toLocaleString("de-DE")}</b></div>
    <div class="kpi">Günstigste<b>${cheapest && isFree(cheapest) ? "gratis" : money(cheapest?.min_kwh_price, cur)}</b></div>
    <div class="kpi">Median AC<b>${money(median(acPrices), cur)}</b></div>
    <div class="kpi">Median DC<b>${money(median(dcPrices), cur)}</b></div>${capMsg}`
    : `<div class="msg">${emptyMsg}</div>`;
  $("legend").hidden = !vals.length;

  // Karte
  layer.clearLayers(); markers.clear();
  shown.forEach((s) => {
    const v = s[metric];
    const col = colorFor(v, lo, hi);
    const label = v == null ? "?" : isFree(s) ? "gratis" : p.sort === "estimate" ? Math.round(v) + "€" : num(v, 2);
    const icon = L.divIcon({ className: "", html: `<div class="pin ${v == null ? "nop" : ""}" style="${col ? "background:" + col : ""}">${esc(label)}</div>`, iconSize: [0, 0] });
    const m = L.marker([s.lat, s.lon], { icon, title: s.name || "" }).addTo(layer);
    m.on("click", () => select(s.id, true));
    markers.set(s.id, m);
  });

  // Liste
  const list = $("list"); list.innerHTML = "";
  const tpl = $("cardTpl");
  const frag = document.createDocumentFragment();
  shown.forEach((s) => {
    const li = tpl.content.firstElementChild.cloneNode(true);
    li.dataset.id = s.id;
    const priceBox = li.querySelector(".price");
    priceBox.querySelector("b").textContent = s.min_kwh_price == null ? "k. A." : isFree(s) ? "gratis" : num(s.min_kwh_price, 2);
    priceBox.querySelector("small").textContent = s.min_kwh_price == null ? "kein Preis" : isFree(s) ? "0 €/kWh" : (s.currency || "EUR") + "/kWh";
    const col = colorFor(s.min_kwh_price, plo, phi);
    if (col) priceBox.style.background = col;
    li.querySelector(".name").textContent = s.name || s.address || "Ladestation";
    li.querySelector(".sub").textContent = [s.operator, [s.address, s.city].filter(Boolean).join(", "), num(s.distance_km, 1) + " km"].filter(Boolean).join(" · ");
    const chips = li.querySelector(".chips");
    const addChip = (t, cls = "") => { const c = document.createElement("span"); c.className = "chip " + cls; c.textContent = t; chips.append(c); };
    if (s.max_power_kw) addChip(Math.round(s.max_power_kw) + " kW", s.max_power_kw >= 50 ? "dc" : "");
    addChip(`${s.n_points} Ladepunkt${s.n_points === 1 ? "" : "e"}`);
    if (s.n_available) addChip(`${s.n_available} frei`, "free");
    const anyTime = s.points.some((pt) => pt.connectors.some((c) => c.tariff?.time_per_min));
    const anyIdle = s.points.some((pt) => pt.connectors.some((c) => c.tariff?.idle_per_min));
    if (anyTime) addChip("+ Zeitpreis", "warn");
    if (anyIdle) addChip("Blockiergebühr", "warn");
    if (s.points.some((pt) => pt.connectors.some((c) => c.tariff?.plus_fees))) addChip("zzgl. Gebühren & MwSt.", "warn");
    if (s.min_kwh_price != null && s.max_kwh_price != null && s.max_kwh_price > s.min_kwh_price) addChip(`bis ${num(s.max_kwh_price, 2)}`);
    li.querySelector(".est").innerHTML = s.min_estimate == null ? "" : `≈ ${p.kwh} kWh<b>${esc(money(s.min_estimate, s.currency))}</b>`;
    li.querySelector(".head").addEventListener("click", () => select(s.id, false));
    frag.append(li);
  });
  list.append(frag);
  if (selectedId && shown.some((s) => s.id === selectedId)) select(selectedId, false, true);
}

function detailHtml(s, p) {
  const rows = [];
  s.points.forEach((pt) => pt.connectors.forEach((c) => {
    const t = c.tariff || {};
    const cur = t.currency || s.currency || "EUR";
    rows.push(`<tr>
      <td><span class="status-dot ${esc(pt.status)}" title="${esc(STATUS[pt.status] || pt.status || "Status unbekannt")}"></span>${esc(CONNECTORS[c.standard] || c.standard || "?")}<br><small>${c.power_kw ? Math.round(c.power_kw) + " kW " : ""}${esc(pt.power_type || "")}</small></td>
      <td>${c.tariff ? money(t.energy_per_kwh, cur, 2) : "<em>kein Preis</em>"}</td>
      <td>${t.time_per_min ? money(t.time_per_min, cur, 3) + "/min" : "–"}</td>
      <td>${t.flat_per_session ? money(t.flat_per_session, cur) : "–"}</td>
      <td>${t.idle_per_min ? money(t.idle_per_min, cur, 2) + "/min" + (t.idle_after_min ? `<br><small>ab ${num(t.idle_after_min, 0)} min</small>` : "") : "–"}</td>
      <td><b>${money(c.estimate, cur)}</b></td>
    </tr>`);
  }));
  const descs = [...new Set(s.points.flatMap((pt) => pt.connectors.map((c) => c.tariff?.description).filter(Boolean)))];
  const timeDep = s.points.some((pt) => pt.connectors.some((c) => c.tariff?.time_dependent));
  const tkey = s.points.flatMap((pt) => pt.connectors.map((c) => c.tariff?.key)).find(Boolean);
  const updated = s.points.flatMap((pt) => pt.connectors.map((c) => c.tariff?.updated_at)).filter(Boolean).sort().pop();
  return `
    <table>
      <thead><tr><th>Anschluss</th><th>kWh</th><th>Zeit</th><th>Start</th><th>Blockieren</th><th>≈ ${p.kwh} kWh</th></tr></thead>
      <tbody>${rows.join("")}</tbody>
    </table>
    ${timeDep ? '<div class="desc">⚠︎ Preis hängt von Uhrzeit oder Wochentag ab – angezeigt ist der Grundtarif.</div>' : ""}
    ${descs.length ? `<div class="desc">${esc(descs.join("\n"))}</div>` : ""}
    <div class="desc">Quelle: ${esc(s.source)}${updated ? " · Tarif aktualisiert " + esc(new Date(updated).toLocaleString("de-DE")) : ""}</div>
    <div class="actions">
      <a href="https://www.openstreetmap.org/directions?to=${s.lat},${s.lon}" target="_blank" rel="noopener">Route</a>
      ${tkey ? `<a href="#" data-hist="${esc(tkey)}">Preisverlauf</a>` : ""}
    </div>
    <div class="hist"></div>`;
}

function select(id, fromMap, keepScroll = false) {
  const prev = selectedId; selectedId = id;
  document.querySelectorAll(".card").forEach((li) => {
    const on = li.dataset.id === id;
    li.classList.toggle("active", on);
    const det = li.querySelector(".detail");
    if (on) {
      const s = data.find((x) => x.id === id);
      det.innerHTML = detailHtml(s, params());
      det.hidden = prev === id && !fromMap && !keepScroll ? !det.hidden : false;
      const h = det.querySelector("[data-hist]");
      if (h) h.addEventListener("click", (ev) => { ev.preventDefault(); showHistory(h.dataset.hist, det.querySelector(".hist"), s.currency, s.tile); });
      if (fromMap && !keepScroll) li.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } else det.hidden = true;
  });
  markers.forEach((m, mid) => m.getElement()?.firstElementChild?.classList.toggle("sel", mid === id));
  if (!fromMap && !keepScroll) { const s = data.find((x) => x.id === id); if (s) map.panTo([s.lat, s.lon]); }
}

async function showHistory(key, el, cur, tile) {
  el.textContent = "Lade Verlauf …";
  try {
    if (!histCache.has(tile)) histCache.set(tile, fetch(`${DATA}history/${tile}.json?v=${encodeURIComponent(index.generated_at)}`).then((r) => r.json()));
    const rows = (await histCache.get(tile))[key] || [];
    if (!rows.length) { el.textContent = "Noch kein Verlauf."; return; }
    el.innerHTML = rows.map(([at, e, t, f]) => `${esc(new Date(at).toLocaleString("de-DE"))}: ${money(e, cur)}/kWh` +
      (t ? ` + ${money(t, cur, 3)}/min` : "") + (f ? ` + ${money(f, cur)} Start` : "")).join("<br>");
  } catch { el.textContent = "Verlauf nicht verfügbar."; }
}

// ---------------------------------------------------------------- Standort
function setCenter(lat, lon, zoom) {
  center = { lat: +lat, lon: +lon };
  if (zoom != null) lastFit = "";   // Ortssuche/Standort: auf den Umkreis zoomen
  map.setView([center.lat, center.lon], zoom ?? map.getZoom());
  scheduleLoad();
}

$("controls").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const q = $("q").value.trim();
  if (!q) return;
  try {
    const r = await fetch("https://nominatim.openstreetmap.org/search?format=json&limit=1&q=" + encodeURIComponent(q), { headers: { "Accept-Language": "de" } });
    const [hit] = await r.json();
    if (!hit) { $("summary").innerHTML = '<div class="msg">Ort nicht gefunden.</div>'; return; }
    setCenter(hit.lat, hit.lon, 13);
  } catch { $("summary").innerHTML = '<div class="msg">Ortssuche nicht erreichbar.</div>'; }
});
$("locate").addEventListener("click", () => {
  if (!navigator.geolocation) return;
  navigator.geolocation.getCurrentPosition((pos) => setCenter(pos.coords.latitude, pos.coords.longitude, 14),
    () => { $("summary").innerHTML = '<div class="msg">Standort nicht freigegeben.</div>'; });
});
map.on("click", (e) => setCenter(e.latlng.lat, e.latlng.lng));
["radius", "useRadius", "ptype", "connector", "minkw", "kwh", "carkw", "onlyPriced"].forEach((id) => $(id).addEventListener("input", scheduleLoad));
$("sort").addEventListener("input", () => render(params(), false));

const fmtTime = (iso) => new Date(iso).toLocaleString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" });
function ago(iso) {
  const min = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (min < 1) return "gerade eben";
  if (min < 60) return `vor ${min} Min.`;
  const h = Math.round(min / 60);
  return h < 48 ? `vor ${h} Std.` : `vor ${Math.round(h / 24)} Tagen`;
}

function renderStatus(ix) {
  const el = $("dataStatus");
  const failed = ix.sources.filter((x) => !x.ok).map((x) => providerLabel(x.name));
  const ageMin = (Date.now() - new Date(ix.generated_at).getTime()) / 60000;
  el.innerHTML = "";
  const when = document.createElement("span");
  when.className = "when" + (ageMin > 180 ? " stale" : "");
  when.textContent = `Daten zuletzt geladen: ${fmtTime(ix.generated_at)} (${ago(ix.generated_at)})`;
  el.append(when, document.createTextNode(
    ` · ${ix.totals.stations.toLocaleString("de-DE")} Stationen · ${ix.totals.tariffs.toLocaleString("de-DE")} Tarife` +
    (failed.length ? ` · älterer Stand bei: ${failed.join(", ")}` : "")));
  el.title = "Stand je Quelle:\n" + ix.sources.map((x) =>
    `${providerLabel(x.name)}: ${x.data_from ? fmtTime(x.data_from) : "–"}${x.ok ? "" : " (letzter Abruf fehlgeschlagen)"}`).join("\n");
}

async function loadStatus() {
  try {
    const ix = await getIndex();
    $("demoBanner").hidden = !ix.demo;
    renderStatus(ix);
    setInterval(() => renderStatus(ix), 60000); // Alter jede Minute nachführen
  } catch { $("dataStatus").textContent = "Noch keine Daten – Scraper ausführen (python -m scraper.run)."; }
}

restoreParams();
loadStatus();
load();

