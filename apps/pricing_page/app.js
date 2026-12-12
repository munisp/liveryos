/* LiveryOS Pricing Page — static PWA.
 *
 * Honest pricing: no fake purchase flow, no fake signup that pretends to
 * activate an account. CTAs are "Contact sales" and "Book the demo_day walkthrough".
 * Prices are rendered from integer minor units to avoid floating-point
 * drift and to match the backend convention (EUR/NGN in minor units).
 */
"use strict";

const $ = (id) => document.getElementById(id);

// Minor-unit price sources (operator-editable JSON would replace this)
const PRICES = {
  PT: {
    commissionRate: 8,
    saasMinor: 29900,   // EUR 299.00
    saasNormalMinor: 49900,
    enterpriseFromMinor: 112425, // EUR 1,124.25 (25% off 149900)
    enterpriseNormalMinor: 149900,
    migration: {
      exportMinor: 0,      // free for pilot
      rateCardMinor: 0,
      booksMinor: 0,
      trainingMinor: 0,
      hypercareMinor: 0,
    },
    currency: "EUR",
  },
  NG: {
    commissionRate: 8,
    saasMinor: 15000000,   // NGN 150,000.00
    saasNormalMinor: 25000000,
    enterpriseFromMinor: 56250000, // NGN 562,500.00 (25% off 75000000)
    enterpriseNormalMinor: 75000000,
    migration: {
      exportMinor: 0,
      rateCardMinor: 0,
      booksMinor: 0,
      trainingMinor: 0,
      hypercareMinor: 0,
    },
    currency: "NGN",
  },
};

function fmt(minor, ccy) {
  return new Intl.NumberFormat(undefined, { style: "currency", currency: ccy })
    .format(minor / 100);
}

function showOfflineBanner(show) {
  const banner = $("offlineBanner");
  if (banner) banner.classList.toggle("show", show);
}

function setMarket(market) {
  const isPT = market === "PT";
  $("marketPT").classList.toggle("active", isPT);
  $("marketNG").classList.toggle("active", !isPT);
  $("btnPT").classList.toggle("active", isPT);
  $("btnNG").classList.toggle("active", !isPT);
  $("btnPT").setAttribute("aria-pressed", isPT ? "true" : "false");
  $("btnNG").setAttribute("aria-pressed", isPT ? "false" : "true");

  const p = PRICES[market];

  // Update SaaS price display from minor units
  const saasEl = isPT ? $("ptSaasPrice") : $("ngSaasPrice");
  if (saasEl) {
    saasEl.innerHTML = `${fmt(p.saasMinor, p.currency)} <span class="period">/ month</span>`;
  }

  // Update migration line items from minor units
  if (isPT) {
    $("ptMigration").textContent = fmt(p.migration.exportMinor, p.currency);
    $("ptRate").textContent = fmt(p.migration.rateCardMinor, p.currency);
    const books = $("ptBooks");
    if (books) books.textContent = fmt(p.migration.booksMinor ?? 0, p.currency);
    $("ptTrain").textContent = fmt(p.migration.trainingMinor, p.currency);
    $("ptCare").textContent = fmt(p.migration.hypercareMinor, p.currency);
    const total = p.migration.exportMinor + p.migration.rateCardMinor
                + (p.migration.booksMinor ?? 0)
                + p.migration.trainingMinor + p.migration.hypercareMinor;
    $("ptTotal").textContent = fmt(total, p.currency);
  }
}

$("btnPT").addEventListener("click", () => setMarket("PT"));
$("btnNG").addEventListener("click", () => setMarket("NG"));

// Contact-sales buttons: show honest toast, never fake-activate
document.querySelectorAll("button[aria-label^='Contact sales']").forEach((btn) => {
  btn.addEventListener("click", () => {
    showToast("Contact sales at sales@liveryos.example — we will respond within one business day.");
  });
});

function showToast(msg) {
  let toast = $("toast");
  if (!toast) {
    toast = document.createElement("div");
    toast.id = "toast";
    toast.className = "liv-toast";
    toast.setAttribute("role", "status");
    toast.setAttribute("aria-live", "polite");
    document.body.appendChild(toast);
  }
  toast.textContent = msg;
  toast.classList.add("show");
  setTimeout(() => toast.classList.remove("show"), 4000);
}

window.addEventListener("online", () => showOfflineBanner(false));
window.addEventListener("offline", () => showOfflineBanner(true));

// Initialise
setMarket("PT");
