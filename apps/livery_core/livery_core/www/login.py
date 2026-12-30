"""/login: straight to the Keycloak sign-in page (replaces Frappe's password form).

- Signed in already: back to where you were going (or the desk).
- ?signed-out=1 (the desk's Log out): end the Keycloak session too, then come back
  here, which shows the Keycloak sign-in page again.
- Otherwise: Keycloak's authorize URL with a single-use state.
"""

import frappe
from frappe.www.login import sanitize_redirect

from livery_core import sign_in

no_cache = 1


def _go(url):
    frappe.local.flags.redirect_location = url
    raise frappe.Redirect(302)  # never 301: browsers would cache a one-time state


def get_context(context):
    args = frappe.local.request.args
    redirect_to = sanitize_redirect(args.get("redirect-to")) or "/app"
    if frappe.session.user != "Guest":
        _go(redirect_to)
    if sign_in.keycloak_ready():
        if args.get("signed-out"):
            url = sign_in.logout_url(frappe.utils.get_url())
            if url:
                _go(url)
        _go(sign_in.login_url(redirect_to))
    context.no_header = True
    context.title = "Sign in"
    return context
