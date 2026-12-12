/* LiveryOS triage review console.
 *
 * The console NEVER labels around the rules: every label goes to the
 * server (livery_core.review queue) which enforces reviewer identity,
 * reviews.label permission, tenant isolation, and write-once labels.
 * A conflict ("already labeled by another reviewer") is shown verbatim —
 * the first label stands; the console does not retry or override.
 *
 * Phase BD: added tenant-scoped search across rides, drivers, passengers,
 * corporate accounts, and lost & found cases.  Results are ranked server-
 * side and rendered with highlighted match context.  Empty results are
 * honest — the UI says "No results" rather than faking data.
 */
"use strict";

const API = "/api/method/livery_core.api.review";
const SEARCH_API = "/api/method/livery_core.api.search_api.search";
const $ = (id) => document.getElementById(id);
const INTENTS = ["transport", "dining", "hotel", "multi_service", "unclear"];

function showOfflineBanner(show) {
  const banner = $("offlineBanner");
  if (banner) banner.classList.toggle("show", show);
}

function showSkeleton(show) {
  const sk = $("skeleton");
  if (sk) sk.hidden = !show;
}

async function api(path, body) {
  const res = await fetch(`${API}.${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  if (!res.ok) throw new Error(`request failed (${res.status})`);
  return (await res.json()).message;
}

function tenantFromHost() {
  return location.hostname.split(".")[0];
}

function fmtConfidence(c) {
  if (c === null || c === undefined) {
    return '<span class="fallback">fallback-rules (no confidence)</span>';
  }
  return `confidence ${(c * 100).toFixed(0)}%`;
}

function renderRow(item) {
  const el = document.createElement("div");
  el.className = "review-row";
  el.innerHTML = `
    <div class="meta">
      <span>predicted <b>${item.intent_pred}</b></span>
      <span>${fmtConfidence(item.confidence)}</span>
      <span>complexity ${item.complexity ?? "—"}</span>
      <span>action <b>${item.action}</b></span>
      <span>${item.recorded_at}</span>
    </div>
    <form class="label">
      <select name="intent" required aria-label="True intent">
        <option value="">true intent…</option>
        ${INTENTS.map((i) => `<option>${i}</option>`).join("")}
      </select>
      <select name="outcome" required aria-label="Outcome">
        <option value="">outcome…</option>
        <option value="true">outcome OK</option>
        <option value="false">outcome bad</option>
      </select>
      <input type="text" name="reason" placeholder="reason (required, audited)" required aria-label="Reason for label">
      <button type="submit" aria-label="Submit label">Label</button>
      <div class="msg" hidden></div>
    </form>`;
  el.querySelector("form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    const msg = f.querySelector(".msg");
    const btn = f.querySelector("button");
    btn.disabled = true;
    msg.hidden = false;
    try {
      await api("label", {
        tenant: tenantFromHost(),
        row_id: item.row_id,
        intent_label: f.intent.value,
        outcome_ok: f.outcome.value === "true",
        reason: f.reason.value,
      });
      msg.className = "msg ok";
      msg.textContent = "Labeled — write-once, now feeds calibration.";
      setTimeout(() => { el.remove(); refreshStats(); maybeEmpty(); }, 900);
    } catch (err) {
      // Write-once conflicts and permission denials land here, verbatim.
      msg.className = "msg err";
      msg.textContent = err.message;
      btn.disabled = false;
      if (!navigator.onLine) showOfflineBanner(true);
    }
  });
  return el;
}

function maybeEmpty() {
  $("empty").hidden = $("queue").children.length > 0;
}

async function refreshStats() {
  try {
    const s = await api("stats", { tenant: tenantFromHost() });
    $("stats").textContent =
      `${s.pending} pending · ${s.labeled} labeled · ${s.label_conflicts} conflicts`;
  } catch (e) {
    $("stats").textContent = "stats unavailable";
    if (!navigator.onLine) showOfflineBanner(true);
  }
}

async function init() {
  showSkeleton(true);
  try {
    const items = await api("pending", { tenant: tenantFromHost() });
    items.forEach((i) => $("queue").appendChild(renderRow(i)));
  } catch (e) {
    $("queue").innerHTML =
      `<p class="msg err">Review queue unavailable — ${e.message}. ` +
      "Labeling requires an ACTIVE owner/dispatcher session.</p>";
    if (!navigator.onLine) showOfflineBanner(true);
  }
  showSkeleton(false);
  maybeEmpty();
  refreshStats();
}

window.addEventListener("online", () => showOfflineBanner(false));
window.addEventListener("offline", () => showOfflineBanner(true));

init();

// ---------------------------------------------------------------------------
// Search (Phase BD)
// ---------------------------------------------------------------------------

let _searchCursor = null;
let _searchQuery = "";

function renderSearchResult(r) {
  const el = document.createElement("div");
  el.className = "result-row";
  const hl = r.highlighted || {};
  const ctx = [];
  for (const f of r.matched_fields || []) {
    const txt = hl[f];
    if (txt) ctx.push(`<span class="pill">${f}</span> ${txt}`);
  }
  el.innerHTML = `
    <div class="meta">
      <span><b>${escapeHtml(r.title)}</b></span>
      <span class="pill">${r.kind}</span>
      <span>status <b>${r.status}</b></span>
      <span>score ${r.score}</span>
    </div>
    <div class="ctx">${escapeHtml(r.subtitle)}</div>
    ${ctx.length ? `<div class="ctx">${ctx.join(" · ")}</div>` : ""}`;
  return el;
}

function escapeHtml(str) {
  if (str == null) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

async function doSearch(append) {
  const input = $("searchInput");
  const q = input.value.trim();
  if (!append) {
    _searchQuery = q;
    _searchCursor = null;
    $("searchResults").innerHTML = "";
  }
  if (!q && !append) {
    $("searchMeta").hidden = true;
    $("searchEmpty").hidden = true;
    $("loadMoreBtn").hidden = true;
    return;
  }
  const btn = $("searchBtn");
  btn.disabled = true;
  try {
    const url = new URL(SEARCH_API, location.origin);
    url.searchParams.set("tenant", tenantFromHost());
    url.searchParams.set("q", q || _searchQuery);
    url.searchParams.set("user", "owner:" + tenantFromHost());
    url.searchParams.set("limit", "20");
    if (_searchCursor) url.searchParams.set("cursor", _searchCursor);
    const res = await fetch(url.toString(), { method: "GET" });
    if (!res.ok) throw new Error(`search failed (${res.status})`);
    const data = (await res.json()).message;
    const container = $("searchResults");
    if (!append) container.innerHTML = "";
    if (data.results && data.results.length) {
      data.results.forEach((r) => container.appendChild(renderSearchResult(r)));
      $("searchEmpty").hidden = true;
    } else if (!append) {
      $("searchEmpty").hidden = false;
    }
    _searchCursor = data.cursor || null;
    $("loadMoreBtn").hidden = !_searchCursor;
    const meta = $("searchMeta");
    meta.hidden = false;
    meta.textContent = `Query: "${data.query}" · ${data.total} total` +
      (data.cursor ? " · more available" : "");
  } catch (err) {
    const meta = $("searchMeta");
    meta.hidden = false;
    meta.textContent = "Search unavailable — " + err.message;
    if (!navigator.onLine) showOfflineBanner(true);
  } finally {
    btn.disabled = false;
  }
}

$("searchBtn").addEventListener("click", () => doSearch(false));
$("searchInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter") doSearch(false);
});
$("loadMoreBtn").addEventListener("click", () => doSearch(true));
