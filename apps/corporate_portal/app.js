/* LiveryOS corporate portal (GA corporate-booking-tool parity).
 *
 * The portal NEVER books around policy: it calls the policy evaluation
 * endpoint first (livery_core.widget.corporate.evaluate_booking on the
 * bench) and renders the decision verbatim — including "needs approval".
 * A rejected booking shows the rejection reason; there is no "book anyway"
 * button. PO-required accounts get a hard-required PO field client-side
 * too, but the server decision is the only one that counts.
 */
"use strict";

const API = "/api/method/livery_core.api.corporate";
const $ = (id) => document.getElementById(id);
const CLASSES = ["economy", "business", "executive", "sprinter"];

let account = null;   // server-trimmed account view: travelers, centers, flags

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

function fmt(minor, ccy) {
  return new Intl.NumberFormat(undefined, { style: "currency", currency: ccy })
    .format(minor / 100);
}

async function init() {
  CLASSES.forEach((c) => $("cls").appendChild(new Option(c, c)));
  showSkeleton(true);
  try {
    account = await api("account_view", { tenant: tenantFromHost() });
  } catch (e) {
    showSkeleton(false);
    $("emptyBook").hidden = false;
    $("bookCard").hidden = true;
    $("decision").hidden = false;
    $("decision").classList.add("err");
    $("decision").textContent = `Portal unavailable — ${e.message}`;
    return;
  }
  showSkeleton(false);
  account.travelers.forEach((t) =>
    $("traveler").appendChild(new Option(t.name, t.traveler_id)));
  account.cost_centers.forEach((c) =>
    $("center").appendChild(new Option(`${c.code} — ${c.name}`, c.code)));
  $("ponote").textContent = account.po_required
    ? `This account requires a PO number on every booking (${account.currency} billing).`
    : "PO optional on this account.";
  if (account.po_required) $("po").required = true;
  $("decision").hidden = false;
  $("decision").textContent =
    `${account.name} — monthly billing in ${account.currency}. ` +
    "Policy is checked before every booking; rejections are final here.";
}

function tenantFromHost() { return location.hostname.split(".")[0] || "demo"; }

$("book").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const box = $("decision");
  box.classList.remove("err");
  box.hidden = false;
  box.textContent = "Checking policy…";
  try {
    const d = await api("evaluate_and_book", {
      tenant: tenantFromHost(),
      traveler_id: $("traveler").value,
      pickup: $("pickup").value,
      dropoff: $("dropoff").value,
      pickup_at: $("when").value,
      service_class: $("cls").value,
      cost_center: $("center").value,
      po_number: $("po").value,
    });
    if (d.needs_approval) {
      box.textContent = `Sent for approval (${d.approver}) — ${d.reason}. ` +
        `Estimated ${fmt(d.quoted_minor, d.currency)}.`;
    } else {
      box.textContent = `Booked — ${d.sales_order}. ${d.reason}. ` +
        `Billed to ${$("center").value} at month-end (${d.currency}).`;
    }
  } catch (e) {
    // Policy rejections arrive as 4xx with the readable reason — show it as-is.
    box.classList.add("err");
    box.textContent = e.message;
    if (!navigator.onLine) showOfflineBanner(true);
  }
});

/* --- Phase AT: roster + statements self-service ------------------------ */

const CORP_API = "/api/method/livery_core.api.corporate_api";

async function corpApi(path, body) {
  const res = await fetch(`${CORP_API}.${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  if (!res.ok) throw new Error(`request failed (${res.status})`);
  return (await res.json()).message;
}

function customerRef() {
  // The account view already resolves the corporate customer server-side;
  // reuse it so the roster/invoices can never leak across customers.
  return account && account.customer;
}

async function loadRoster() {
  const box = $("roster");
  try {
    const rows = await corpApi("roster", { customer: customerRef() });
    box.innerHTML = "";
    $("emptyRoster").hidden = rows.length > 0;
    if (rows.length) {
      box.innerHTML = rows.map((t) => `<div class="note">${t.full_name} — ${t.contact}` +
          `${t.notes ? ` (${t.notes})` : ""} ` +
          `<a href="#" data-key="${t.traveler_key}" class="rm">remove</a></div>`)
          .join("");
      box.querySelectorAll(".rm").forEach((a) => {
        a.onclick = async (e) => {
          e.preventDefault();
          await corpApi("remove_traveler", { traveler_key: a.dataset.key });
          loadRoster();
        };
      });
    }
  } catch (e) {
    box.innerHTML = `<div class="note err">Roster failed — ${e.message}</div>`;
    if (!navigator.onLine) showOfflineBanner(true);
  }
}

async function loadInvoices() {
  const box = $("invoices");
  try {
    const rows = await corpApi("invoices", { customer: customerRef() });
    box.innerHTML = "";
    $("emptyInvoices").hidden = rows.length > 0;
    if (rows.length) {
      box.innerHTML = rows.map((i) => `<div class="note">${i.invoice_id} — ` +
          `${fmt(i.amount_minor, i.currency)} — ${i.status} ` +
          `(${i.posting_date})</div>`).join("");
    }
  } catch (e) {
    box.innerHTML = `<div class="note err">Statements failed — ${e.message}</div>`;
    if (!navigator.onLine) showOfflineBanner(true);
  }
}

$("addtraveler").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await corpApi("add_traveler", {
      tenant: tenantFromHost(),
      customer: customerRef(),
      full_name: $("tname").value,
      contact: $("tcontact").value,
      notes: $("tnotes").value,
    });
    $("tname").value = $("tcontact").value = $("tnotes").value = "";
    loadRoster();
  } catch (err) {
    $("roster").innerHTML = `<div class="note err">${err.message}</div>`;
    if (!navigator.onLine) showOfflineBanner(true);
  }
});

window.addEventListener("online", () => showOfflineBanner(false));
window.addEventListener("offline", () => showOfflineBanner(true));

init();
loadRoster();
loadInvoices();
