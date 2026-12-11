/* LiveryOS passenger PWA — offline-first tracking (Nigeria-market discipline:
 * every screen works from cache; live data is a bonus, never a prerequisite).
 *
 * Honesty rules enforced in UI:
 * - ETA is rendered WITH its source label ("~12 min (estimate)") — never a
 *   bare number. eta_source "none" renders "—".
 * - Offline state is announced ("offline — showing last known state") with
 *   the timestamp of the last successful update; nothing pretends to be live.
 */
"use strict";

const API = "/api/method/livery_core.api.passenger";   // bench REST mount (Phase 3 bench step)
const CENTRIFUGO_URL = "wss://centrifugo.liveryos.example/connection/websocket";
const $ = (id) => document.getElementById(id);

function tenantFromHost() {
  return location.hostname.split(".")[0] || "demo";
}

function cacheKey(ref) { return `livery.ride.${tenantFromHost()}.${ref}`; }

function fmtFare(minor, ccy) {
  if (minor == null) return "—";
  return new Intl.NumberFormat(undefined, { style: "currency", currency: ccy })
    .format(minor / 100);
}

function showOfflineBanner(show) {
  const banner = $("offlineBanner");
  if (banner) banner.classList.toggle("show", show);
}

function showSkeleton(show) {
  const sk = $("skeleton");
  if (sk) sk.hidden = !show;
}

function render(d, meta) {
  $("ride").hidden = false;
  $("svc").textContent = d.service_class;
  $("status").textContent = d.status.replace(/_/g, " ");
  $("pickup").textContent = d.pickup_address;
  $("dropoff").textContent = d.dropoff_address;
  $("when").textContent = new Date(d.pickup_at).toLocaleString();
  $("driver").textContent = d.driver_name || "—";
  $("vehicle").textContent = d.vehicle_label || "—";
  $("fare").textContent = fmtFare(d.quoted_minor, d.currency);
  $("eta").textContent = d.eta_minutes == null
    ? "—"
    : `~${d.eta_minutes} min (${d.eta_source})`;   // source label — contract rule
  const live = meta && meta.live;
  $("live").className = live ? "liv-live on" : "liv-live off";
  $("live").textContent = live
    ? "● live — updates as they happen"
    : "● offline — showing last known state";
  $("updated").textContent = meta && meta.at
    ? `Last updated ${new Date(meta.at).toLocaleString()}`
    : "";
  showOfflineBanner(!live);
}

async function load(ref) {
  $("err").textContent = "";
  $("empty").hidden = true;
  showSkeleton(true);
  const cached = localStorage.getItem(cacheKey(ref));
  if (cached) {
    const parsed = JSON.parse(cached);
    render(parsed.data, { live: false, at: parsed.at });
    showSkeleton(false);
  }
  try {
    const r = await fetch(`${API}.booking_view?ride_id=${encodeURIComponent(ref)}`);
    const j = await r.json();
    if (!j.ok) { $("err").textContent = j.error.message; showSkeleton(false); return; }
    localStorage.setItem(cacheKey(ref), JSON.stringify({ data: j.data, at: new Date().toISOString() }));
    render(j.data, { live: true, at: new Date().toISOString() });
    showSkeleton(false);
    loadTrack(ref);
    subscribe(ref);
  } catch (e) {
    showSkeleton(false);
    if (!cached) {
      $("empty").hidden = false;
      $("ride").hidden = true;
      $("err").textContent = "No connection and no saved copy of this booking yet.";
    }
    showOfflineBanner(true);
  }
}

/* Live position + status via Centrifugo. If the socket can't connect
 * (weak Nigerian mobile data, captive portals), the cached view above
 * remains and the indicator honestly stays "offline". */
let cent = null;
function subscribe(ref) {
  if (typeof Centrifuge === "undefined") return;
  if (cent) cent.disconnect();
  cent = new Centrifuge(CENTRIFUGO_URL);
  const sub = cent.newSubscription(`tenant:${tenantFromHost()}#positions`);
  sub.on("publication", (ctx) => {
    const p = ctx.data;
    if (p.ride_id !== ref) return;
    const c = localStorage.getItem(cacheKey(ref));
    if (c) {
      const j = JSON.parse(c);
      j.data.eta_minutes = p.eta_minutes ?? j.data.eta_minutes;
      j.data.eta_source = p.eta_source || j.data.eta_source;
      j.at = new Date().toISOString();
      localStorage.setItem(cacheKey(ref), JSON.stringify(j));
      render(j.data, { live: true, at: j.at });
      loadTrack(ref);
    }
  });
  cent.on("connected", () => { $("live").className = "liv-live on"; showOfflineBanner(false); });
  cent.on("disconnected", () => {
    $("live").className = "liv-live off";
    $("live").textContent = "● offline — showing last known state";
    showOfflineBanner(true);
  });
  sub.subscribe();
  cent.connect();
}

$("go").addEventListener("click", () => {
  const ref = $("ref").value.trim();
  if (ref) load(ref);
});
$("refresh").addEventListener("click", () => {
  const ref = $("ref").value.trim();
  if (ref) load(ref);
});
$("wa").addEventListener("click", () => {
  // WhatsApp-first sharing: the tracking link itself is the message — the
  // recipient needs no app install (PWA) and no account.
  const text = `My ride ${$("ref").value.trim()} — live status: ${location.href}`;
  window.open(`https://wa.me/?text=${encodeURIComponent(text)}`, "_blank");
});

if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js");
// Deep link: ?ref=RES-9001 from a WhatsApp message opens straight to tracking.
const q = new URLSearchParams(location.search).get("ref");
if (q) { $("ref").value = q; load(q); }

/* --- Phase AT: live track map ---------------------------------------------
 * Track comes from geo_api.ride_track as a GeoJSON LineString. An empty
 * LineString renders "no track yet" — the map NEVER fabricates a path.
 * Offline: the last rendered track stays on screen, labeled by the same
 * "last known" timestamp discipline as the rest of the page. */
"use strict";

let _map = null;
let _trackLayer = null;

async function loadTrack(rideRef) {
  const wrap = $("mapwrap");
  const note = $("mapnote");
  wrap.hidden = false;
  try {
    const res = await fetch("/api/method/livery_core.api.geo_api.ride_track", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ride_id: rideRef }),
    });
    if (!res.ok) throw new Error(`request failed (${res.status})`);
    const feat = (await res.json()).message;
    if (feat.properties.positions_wired === false) {
      note.textContent = "live tracking not wired on this site — " +
        "position shown above is the last confirmed state";
      return;
    }
    if (!_map) {
      _map = L.map("map").setView([38.7223, -9.1393], 13);
      L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        attribution: "&copy; OpenStreetMap contributors", maxZoom: 19,
      }).addTo(_map);
    }
    const pts = feat.geometry.coordinates;
    if (!pts.length) {
      note.textContent = "no track yet — the car has not sent a fix";
      return;
    }
    note.textContent = `${feat.properties.points} fixes · ` +
      `last ${new Date(feat.properties.last_fix).toLocaleTimeString()}`;
    if (_trackLayer) _map.removeLayer(_trackLayer);
    _trackLayer = L.geoJSON(feat, {
      style: { color: "#1d3a5f", weight: 4 },
    }).addTo(_map);
    const last = pts[pts.length - 1];
    L.circleMarker([last[1], last[0]], {
      radius: 7, color: "#2f5d3a", fillOpacity: 0.9,
    }).addTo(_map);
    _map.fitBounds(_trackLayer.getBounds(), { padding: [24, 24] });
  } catch (e) {
    note.textContent = `map unavailable — ${e.message}`;
  }
}
