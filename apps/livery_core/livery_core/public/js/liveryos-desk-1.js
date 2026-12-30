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
