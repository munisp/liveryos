"""Sign-in is Keycloak only (same model as Concierge Engine).

People reach the back office one way: the Keycloak sign-in page of realm
`liveryos` (Frappe Social Login Key "keycloak", sign-ups denied, so a Keycloak
user gets in only when a LiveryOS user with the same e-mail exists).

Everything else Frappe offers a person is switched off:
- e-mail + password on /login and POST /api/method/login (System Settings
  disable_user_pass_login, enforced by Frappe's LoginManager),
- "login with e-mail link" (one-time keys), forgot-password / update-password,
  self sign-up, the other social providers (Google, GitHub, Facebook, Frappe,
  Office 365, Salesforce, FairLogin, Frappe's own Keycloak preset),
- Frappe as an OAuth2 provider (authorize / token / password grant).
Those methods are replaced through `override_whitelisted_methods` by
`refuse`, which answers 403 for everyone.

Kept, because they are not a person signing in:
- API key + secret (`Authorization: token key:secret`) of machine users such as
  concierge.bridge (no password, made by erp-bridge-setup.sh),
- the partner API's X-Api-Key / Keycloak bearer tokens and the signed webhooks.
Break-glass is cluster access (bench console in the pod), not a password.
"""

import frappe

PROVIDER = "keycloak"

# Frappe guest methods that would let a person in without Keycloak.
REFUSED_METHODS = (
    # one-time e-mail links and their tokens
    "frappe.www.login.send_login_link",
    "frappe.www.login.login_via_key",
    "frappe.www.login.login_via_token",
    # passwords: reset e-mail, set-password page (it signs you in), sign-up
    "frappe.core.doctype.user.user.reset_password",
    "frappe.core.doctype.user.user.update_password",
    "frappe.core.doctype.user.user.sign_up",
    # social providers other than our Keycloak key
    "frappe.integrations.oauth2_logins.login_via_google",
    "frappe.integrations.oauth2_logins.login_via_github",
    "frappe.integrations.oauth2_logins.login_via_facebook",
    "frappe.integrations.oauth2_logins.login_via_frappe",
    "frappe.integrations.oauth2_logins.login_via_office365",
    "frappe.integrations.oauth2_logins.login_via_salesforce",
    "frappe.integrations.oauth2_logins.login_via_fairlogin",
    "frappe.integrations.oauth2_logins.login_via_keycloak",
    # Frappe as an OAuth2 / OpenID provider (incl. the password grant)
    "frappe.integrations.oauth2.authorize",
    "frappe.integrations.oauth2.approve",
    "frappe.integrations.oauth2.get_token",
    "frappe.integrations.oauth2.openid_profile",
    "frappe.integrations.oauth2.openid_configuration",
    "frappe.integrations.oauth2.introspect_token",
)

OVERRIDES = {m: "livery_core.sign_in.refuse" for m in REFUSED_METHODS}

MESSAGE = "LiveryOS signs people in with Keycloak only. Open /login to sign in."


def refuse(*args, **kwargs):
    frappe.throw(MESSAGE, frappe.PermissionError)


# allow_guest so a guest gets this clear 403 rather than a generic one.
if hasattr(frappe, "whitelist"):
    refuse = frappe.whitelist(allow_guest=True, methods=["GET", "POST"])(refuse)


def keycloak_ready() -> bool:
    return bool(frappe.db.exists("Social Login Key", {"name": PROVIDER, "enable_social_login": 1}))


def login_url(redirect_to: str) -> str:
    """Keycloak authorize URL (Authorization Code; state is single-use, kept 10 min by Frappe)."""
    from frappe.utils.oauth import get_oauth2_authorize_url

    return get_oauth2_authorize_url(PROVIDER, redirect_to)


def logout_url(site_url: str) -> str:
    """Keycloak end-session URL that comes back to /login (and so to the sign-in page)."""
    from urllib.parse import urlencode

    key = frappe.db.get_value("Social Login Key", PROVIDER, ["base_url", "client_id"], as_dict=True)
    if not key or not key.base_url:
        return ""
    query = urlencode({"client_id": key.client_id, "post_logout_redirect_uri": site_url.rstrip("/") + "/login"})
    return key.base_url.rstrip("/") + "/protocol/openid-connect/logout?" + query
