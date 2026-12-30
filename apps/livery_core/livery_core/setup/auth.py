"""Keycloak-only sign-in settings (runs after every migrate; safe to repeat).

See livery_core/sign_in.py for the whole model. Password sign-in is switched off
only once the Keycloak Social Login Key exists and is enabled, so a brand-new
site is not locked out before infra's keycloak/setup.sh has run (that script
calls apply() again at its end).
"""

import frappe

from livery_core import sign_in

# Always off: magic links, sign-in by mobile number / user name, self sign-up.
ALWAYS = {
    "System Settings": {"login_with_email_link": 0, "allow_login_using_mobile_number": 0,
                        "allow_login_using_user_name": 0},
    "Website Settings": {"disable_signup": 1},
}
# Off once Keycloak is ready: e-mail + password (incl. POST /api/method/login).
WITH_KEYCLOAK = {"System Settings": {"disable_user_pass_login": 1}}


def wanted(keycloak_ready: bool) -> dict:
    out = {doctype: dict(values) for doctype, values in ALWAYS.items()}
    if keycloak_ready:
        for doctype, values in WITH_KEYCLOAK.items():
            out.setdefault(doctype, {}).update(values)
    return out


def apply():
    ready = sign_in.keycloak_ready()
    for doctype, values in wanted(ready).items():
        if not frappe.db.exists("DocType", doctype):
            continue
        meta = frappe.get_meta(doctype)
        for field, value in values.items():
            if meta.has_field(field) and frappe.db.get_single_value(doctype, field) != value:
                frappe.db.set_single_value(doctype, field, value)
    if not ready:
        print("livery_core: Keycloak sign-in not set up yet; password sign-in stays on until keycloak/setup.sh runs")
    frappe.clear_cache()
