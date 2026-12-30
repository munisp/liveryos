"""Keycloak-only sign-in: hooks, settings and the /login page (frappe stubbed)."""
import ast
import importlib
import sys
import types
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent / "apps" / "livery_core"
sys.path.insert(0, str(APP))


class PermissionError_(Exception):
    pass


class Redirect(Exception):
    def __init__(self, http_status_code=301):
        self.http_status_code = http_status_code


def _stub_frappe(social_key=None, user="Guest", args=None):
    fr = types.ModuleType("frappe")
    fr.PermissionError = PermissionError_
    fr.Redirect = Redirect
    fr.local = types.SimpleNamespace(flags=types.SimpleNamespace(redirect_location=None),
                                     request=types.SimpleNamespace(args=args or {}))
    fr.session = types.SimpleNamespace(user=user)
    fr.whitelisted = []

    def whitelist(**kw):
        def deco(fn):
            fr.whitelisted.append((fn.__name__, kw))
            return fn
        return deco

    def throw(msg, exc=Exception):
        raise exc(msg)

    class DB:
        def exists(self, doctype, filters=None):
            return bool(social_key and social_key.get("enable_social_login"))

        def get_value(self, doctype, name, fields, as_dict=False):
            return types.SimpleNamespace(**social_key) if social_key else None

    fr.whitelist, fr.throw, fr.db = whitelist, throw, DB()
    fr.utils = types.SimpleNamespace(get_url=lambda: "https://liveryos.example")
    oauth = types.ModuleType("frappe.utils.oauth")
    oauth.get_oauth2_authorize_url = lambda provider, redirect_to: f"https://kc/auth?p={provider}&to={redirect_to}"
    www_login = types.ModuleType("frappe.www.login")
    www_login.sanitize_redirect = lambda r: r
    sys.modules.update({"frappe": fr, "frappe.utils": fr.utils, "frappe.utils.oauth": oauth,
                        "frappe.www": types.ModuleType("frappe.www"), "frappe.www.login": www_login})
    _forget_app_modules()
    return fr


def _forget_app_modules():
    import livery_core
    for m in ("livery_core.sign_in", "livery_core.setup.auth", "livery_core.www.login"):
        sys.modules.pop(m, None)
    if hasattr(livery_core, "sign_in"):
        del livery_core.sign_in


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    for m in ("frappe", "frappe.utils", "frappe.utils.oauth", "frappe.www", "frappe.www.login"):
        sys.modules.pop(m, None)
    _forget_app_modules()


KEY = {"enable_social_login": 1, "base_url": "https://kc/realms/liveryos", "client_id": "liveryos-desk"}


def _hook_overrides():
    tree = ast.parse((APP / "livery_core" / "hooks.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and node.targets[0].id == "override_whitelisted_methods":
            comp = node.value
            return {elt.value for elt in comp.generators[0].iter.elts}, comp.value.value
    raise AssertionError("override_whitelisted_methods missing")


def test_hooks_refuse_every_listed_method():
    _stub_frappe()
    sign_in = importlib.import_module("livery_core.sign_in")
    methods, target = _hook_overrides()
    assert methods == set(sign_in.REFUSED_METHODS)
    assert target == "livery_core.sign_in.refuse"
    for must in ("frappe.www.login.login_via_key", "frappe.core.doctype.user.user.update_password",
                 "frappe.integrations.oauth2.get_token", "frappe.core.doctype.user.user.sign_up"):
        assert must in methods
    # the Keycloak callback itself stays open
    assert "frappe.integrations.oauth2_logins.custom" not in methods


def test_refuse_is_guest_callable_and_refuses():
    fr = _stub_frappe()
    sign_in = importlib.import_module("livery_core.sign_in")
    assert ("refuse", {"allow_guest": True, "methods": ["GET", "POST"]}) in fr.whitelisted
    with pytest.raises(PermissionError_):
        sign_in.refuse(email="someone@example.com")


def test_password_login_goes_off_only_with_keycloak():
    _stub_frappe()
    auth = importlib.import_module("livery_core.setup.auth")
    off = auth.wanted(True)["System Settings"]
    assert off["disable_user_pass_login"] == 1 and off["login_with_email_link"] == 0
    assert auth.wanted(True)["Website Settings"]["disable_signup"] == 1
    assert "disable_user_pass_login" not in auth.wanted(False)["System Settings"]
    assert auth.wanted(False)["System Settings"]["login_with_email_link"] == 0


def _login(**kw):
    _stub_frappe(**kw)
    page = importlib.import_module("livery_core.www.login")
    with pytest.raises(Redirect) as e:
        page.get_context(types.SimpleNamespace())
    assert e.value.http_status_code == 302
    return sys.modules["frappe"].local.flags.redirect_location


def test_login_page_sends_guests_to_keycloak():
    assert _login(social_key=KEY, args={"redirect-to": "/app/livery-ride"}) == \
        "https://kc/auth?p=keycloak&to=/app/livery-ride"


def test_login_page_signed_out_ends_keycloak_session():
    url = _login(social_key=KEY, args={"signed-out": "1"})
    assert url.startswith("https://kc/realms/liveryos/protocol/openid-connect/logout?client_id=liveryos-desk")
    assert "post_logout_redirect_uri=https%3A%2F%2Fliveryos.example%2Flogin" in url


def test_login_page_signed_in_goes_to_desk():
    assert _login(social_key=KEY, user="ops@example.com") == "/app"


def test_login_page_without_keycloak_has_no_password_form():
    _stub_frappe(social_key=None)
    page = importlib.import_module("livery_core.www.login")
    ctx = page.get_context(types.SimpleNamespace())
    assert ctx.title == "Sign in"
    html = (APP / "livery_core" / "www" / "login.html").read_text()
    assert "password" not in html.lower().replace("keycloak", "")
