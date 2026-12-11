/* Lost & found matcher — suggestions come from the server (score-ranked,
 * LOST x FOUND only); ONLY the HUMAN confirm button writes matched_case.
 * Server refusals (same-kind, cross-tenant, illegal transition) are shown
 * verbatim. */
"use strict";

const API = "/api/method/livery_core.api.lost_found_api";
const $ = (id) => document.getElementById(id);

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

async function confirmMatch(a, b, btn) {
  btn.disabled = true;
  $("err").textContent = "";
  try {
    await api("confirm_match", { case_id: a, other_case_id: b });
    await load();
  } catch (e) {
    $("err").textContent = e.message;   // server reason, verbatim
    btn.disabled = false;
    if (!navigator.onLine) showOfflineBanner(true);
  }
}

async function load() {
  const ride = $("ride").value.trim();
  if (!ride) return;
  const list = $("list");
  $("empty").hidden = true;
  showSkeleton(true);
  list.textContent = "";
  $("err").textContent = "";
  try {
    const cases = await api("ride_cases", { ride });
    showSkeleton(false);
    if (!cases.length) {
      $("empty").hidden = false;
      return;
    }
    for (const c of cases) {
      const el = document.createElement("div");
      el.className = "case-row";
      el.innerHTML = `
        <div class="case">${c.status} — ${c.description}</div>
        <div>${c.reporter} · <code>${c.case_id}</code>${
          c.matched_case ? ` · matched to <code>${c.matched_case}</code>` : ""}
        </div>`;
      if (!c.matched_case && (c.status === "LOST" || c.status === "FOUND")) {
        const sugg = await api("suggest", { case_id: c.case_id });
        for (const s of sugg) {
          const ce = document.createElement("div");
          ce.className = "cand";
          ce.innerHTML = `<span>${s.description} · ride ${s.ride}</span>`;
          const btn = document.createElement("button");
          btn.textContent = "Confirm match";
          btn.setAttribute("aria-label", `Confirm match with ${s.case_id}`);
          btn.onclick = () => confirmMatch(c.case_id, s.case_id, btn);
          ce.appendChild(btn);
          el.appendChild(ce);
        }
      }
      list.appendChild(el);
    }
  } catch (e) {
    showSkeleton(false);
    list.textContent = "";
    $("err").textContent = `Could not load — ${e.message}`;
    if (!navigator.onLine) showOfflineBanner(true);
  }
}

window.addEventListener("online", () => showOfflineBanner(false));
window.addEventListener("offline", () => showOfflineBanner(true));
