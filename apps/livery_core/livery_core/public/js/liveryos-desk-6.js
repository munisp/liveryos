// Log out also ends the Keycloak session (/login?signed-out=1), otherwise the next /login would sign
// the same person straight back in. An expired session still goes to /login and back to the same page.
(function () {
  if (!window.frappe || !frappe.Application) return;
  var original = frappe.Application.prototype.redirect_to_login;
  frappe.Application.prototype.redirect_to_login = function () {
    if (this.logged_out) { window.location.href = "/login?signed-out=1"; return; }
    return original.apply(this, arguments);
  };
})();

// 2026-12-31 tabs: every list in a LiveryOS section shows the section's pages as tabs across the top (with how
// many records each has), and opening a section from the sidebar goes straight to its first tab instead of a
// page of buttons. The sections come from setup/navigation.py (frappe.boot.liveryos_tabs).
(function () {
  if (!window.frappe || !frappe.router) return;
  var sections = function () { return (frappe.boot && frappe.boot.liveryos_tabs) || []; };
  var counts = {}, countedAt = 0;

  function sectionOf(doctype) {
    return sections().find(function (s) { return s.tabs.some(function (t) { return t.doctype === doctype; }); });
  }
  function bySlug(slug) {
    return sections().find(function (s) { return frappe.router.slug(s.section) === slug; });
  }
  function count(doctype, el) {
    if (Date.now() - countedAt > 60000) { counts = {}; countedAt = Date.now(); }
    var show = function (n) { el.textContent = n == null ? "" : String(n); };
    if (doctype in counts) return Promise.resolve(counts[doctype]).then(show);
    counts[doctype] = frappe.xcall("frappe.client.get_count", { doctype: doctype }).catch(function () { return null; });
    return counts[doctype].then(show);
  }
  function drawTabs(page, section, current) {
    var head = page.querySelector(".page-head");
    if (!head) return;
    var nav = page.querySelector("nav.lv-tabs");
    if (!nav) {
      nav = document.createElement("nav");
      nav.className = "lv-tabs";
      nav.setAttribute("aria-label", section.section);
      var inner = document.createElement("div");
      inner.className = "container lv-tabs-inner";
      inner.setAttribute("role", "tablist");
      section.tabs.forEach(function (t) {
        var a = document.createElement("a");
        a.className = "lv-tab";
        a.href = "/app/" + frappe.router.slug(t.doctype);
        a.dataset.doctype = t.doctype;
        a.setAttribute("role", "tab");
        var label = document.createElement("span");
        label.textContent = __(t.label);
        var n = document.createElement("span");
        n.className = "lv-tab-count";
        a.appendChild(label); a.appendChild(n);
        inner.appendChild(a);
      });
      nav.appendChild(inner);
      head.insertAdjacentElement("afterend", nav);
    }
    nav.querySelectorAll(".lv-tab").forEach(function (a) {
      var on = a.dataset.doctype === current;
      a.classList.toggle("active", on);
      a.setAttribute("aria-selected", on ? "true" : "false");
      if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
      count(a.dataset.doctype, a.querySelector(".lv-tab-count"));
    });
  }
  // A section opens on its first tab; replaceState keeps Back working. Returns true when it redirected.
  function openFirstTab(route) {
    if (route[0] !== "Workspaces" || route.length !== 2) return false;
    var s = bySlug(frappe.router.slug(route[1]));
    if (!s) return false;
    window.history.replaceState(null, null, "/app/" + frappe.router.slug(s.tabs[0].doctype));
    frappe.router.route();
    return true;
  }
  // Redirect before the workspace draws the section's page of buttons (drawing it and then leaving
  // makes Frappe's workspace view fail on the page it no longer has).
  var W = frappe.views && frappe.views.Workspace;
  if (W && W.prototype && W.prototype.show) {
    var show = W.prototype.show;
    W.prototype.show = function () {
      if (openFirstTab(frappe.get_route() || [])) return;
      return show.apply(this, arguments);
    };
  }
  function onRoute() {
    var route = frappe.get_route() || [];
    if (route[0] === "Workspaces") { if (!(W && W.prototype && W.prototype.show)) openFirstTab(route); return; }
    if (route[0] !== "List" && route[0] !== "Form") return;
    var section = sectionOf(route[1]);
    if (!section) return;
    var tries = 0;
    (function draw() {  // the page is built just after the route changes
      var page = frappe.container && frappe.container.page;
      // Wait for this route's own page: a record opens in page "page-<DocType>", a list in "page-List/<DocType>/...".
      var mine = page && (route[0] === "Form" ? page.id === "page-" + route[1] : page.id.indexOf("page-List/" + route[1]) === 0);
      if (mine && page.querySelector(".page-head") && page.querySelector(".layout-side-section")) {
        drawSide(page, section);
        if (route[0] === "List") drawTabs(page, section, route[1]);
        return;
      }
      if (tries++ < 50) setTimeout(draw, 100);
    })();
  }

  // The LiveryOS sections at the top of the left sidebar of every list and record, as on the home page,
  // so the sidebar always shows where you are (no menu button needed on a desktop).
  var ICONS = { "Rides and bookings": "list", "Chauffeurs and fleet": "users", "Money": "accounting",
                "Clients and partners": "customer", "Admin": "setting" };
  function sideLink(label, href, icon, on) {
    var a = document.createElement("a");
    a.className = "lv-side-item" + (on ? " active" : "");
    a.href = href;
    if (on) a.setAttribute("aria-current", "page");
    var i = document.createElement("span");
    i.className = "lv-side-icon";
    try { i.innerHTML = frappe.utils.icon(icon, "md"); } catch (e) { /* icon is decoration only */ }
    var t = document.createElement("span");
    t.textContent = __(label);
    a.appendChild(i); a.appendChild(t);
    return a;
  }
  // Frappe empties and rebuilds the sidebar after the page opens, so the sections are put back whenever they go.
  function drawSide(page, section) {
    var side = page.querySelector(".layout-side-section");
    if (!side) return;
    side.dataset.lvSection = section.section;
    if (!side.lvWatched) {
      side.lvWatched = true;
      new MutationObserver(function () {
        if (!side.querySelector("nav.lv-side")) insertSide(side, side.dataset.lvSection);
      }).observe(side, { childList: true, subtree: false });
    }
    insertSide(side, section.section);
  }
  function insertSide(side, current) {
    if (side.querySelector("nav.lv-side")) return;
    var nav = document.createElement("nav");
    nav.className = "lv-side";
    nav.setAttribute("aria-label", "LiveryOS");
    nav.appendChild(sideLink("LiveryOS", "/app/liveryos", "getting-started", false));
    sections().forEach(function (s) {
      nav.appendChild(sideLink(s.section, "/app/" + frappe.router.slug(s.section), ICONS[s.section] || "list",
                               s.section === current));
    });
    side.insertBefore(nav, side.firstChild);
  }
  frappe.router.on("change", onRoute);
  $(document).on("app_ready", onRoute);
  if (frappe.container && frappe.container.page) onRoute();
})();
