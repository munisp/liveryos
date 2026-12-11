/* Operations map — drivers from geo_api.dispatch_map as GeoJSON.
 * Stale fixes (>120s old) render grey and are LABELED stale; when the
 * position pipeline is unwired the banner says so instead of showing
 * an empty map that looks like "no drivers online". */
"use strict";

const API = "/api/method/livery_core.api.geo_api.dispatch_map";
const REFRESH_MS = 15000;

const map = L.map("map").setView([38.7223, -9.1393], 12);   // Lisboa default
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  attribution: "&copy; OpenStreetMap contributors",
  maxZoom: 19,
}).addTo(map);

let layer = null;

function showOfflineBanner(show) {
  const banner = document.getElementById("offlineBanner");
  if (banner) banner.classList.toggle("show", show);
}

async function refresh() {
  const meta = document.getElementById("meta");
  try {
    const res = await fetch(API, { method: "POST",
      headers: { "Content-Type": "application/json" }, body: "{}" });
    if (!res.ok) throw new Error(`request failed (${res.status})`);
    const fc = (await res.json()).message;
    if (fc.positions_wired === false) {
      meta.textContent = "position pipeline not wired on this site — " +
        "no live data (this map does not simulate pins)";
      return;
    }
    const n = fc.features.length;
    const stale = fc.features.filter((f) => f.properties.stale).length;
    meta.textContent = `${n} driver(s) · ${stale} stale (>2 min) · ` +
      `updated ${new Date().toLocaleTimeString()}`;
    if (layer) map.removeLayer(layer);
    layer = L.geoJSON(fc, {
      pointToLayer: (f, latlng) => L.circleMarker(latlng, {
        radius: 8,
        color: f.properties.stale ? "#888" : "#2f5d3a",
        fillOpacity: 0.8,
      }),
      onEachFeature: (f, l) => l.bindPopup(
        `<b>${f.properties.driver_id || "driver"}</b><br>` +
        `${f.properties.stale ? "STALE — " : ""}fix ${f.properties.age_seconds}s ago<br>` +
        `${Math.round(f.properties.speed_kmh || 0)} km/h`),
    }).addTo(map);
    showOfflineBanner(false);
  } catch (e) {
    meta.textContent = `map refresh failed — ${e.message}`;
    showOfflineBanner(true);
  }
}

window.addEventListener("online", () => showOfflineBanner(false));
window.addEventListener("offline", () => showOfflineBanner(true));

refresh();
setInterval(refresh, REFRESH_MS);
