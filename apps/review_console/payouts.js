/* Payout approval — reads the DRAFT/APPROVED queues and performs the
 * human transitions. Illegal jumps are refused by the server; the reason
 * is shown verbatim, never swallowed. */
"use strict";

const API = "/api/method/livery_core.api.payout_api";
const $ = (id) => document.getElementById(id);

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

function row(b, action, target) {
  const el = document.createElement("div");
  el.className = "row";
  el.innerHTML = `
    <div class="meta">
      <div class="amount">${fmt(b.total_minor, b.currency)}</div>
      <div>${b.driver_id} · ${b.period}</div>
      <div><code>${b.batch_id}</code> · ${b.status}</div>
    </div>`;
  const btn = document.createElement("button");
  btn.textContent = action;
  btn.onclick = async () => {
    btn.disabled = true;
    $("err").textContent = "";
    try {
      await api("transition_batch", { batch_id: b.batch_id, to: target });
      await load();
    } catch (e) {
      $("err").textContent = e.message;   // server reason, verbatim
      btn.disabled = false;
    }
  };
  el.appendChild(btn);
  return el;
}

async function load() {
  const list = $("list");
  list.textContent = "Loading…";
  try {
    const drafts = await api("pending_batches", {});
    const approved = await api("pending_batches", { status: "APPROVED" });
    list.textContent = "";
    if (!drafts.length && !approved.length) {
      list.textContent = "No batches awaiting action.";
      return;
    }
    for (const b of drafts) list.appendChild(row(b, "Approve", "APPROVED"));
    for (const b of approved) list.appendChild(row(b, "Mark paid", "PAID"));
  } catch (e) {
    list.textContent = "";
    $("err").textContent = `Could not load queues — ${e.message}`;
  }
}

load();
