"""/complete_signup: there is no self sign-up (people are added in Keycloak), so this page only sends people to sign in."""

import frappe

no_cache = 1


def get_context(context):
    frappe.local.flags.redirect_location = "/login"
    raise frappe.Redirect(302)
