"""LiveryOS look for the back office (runs after every migrate; safe to repeat).

ERPNext ships as a general business suite. LiveryOS only uses part of it, so:
- the app name, logo and favicon say LiveryOS (sign-in page, navbar, browser tab);
- ERPNext's getting-started guide is switched off;
- workspaces LiveryOS does not use are hidden from the sidebar (a System Manager
  can show them again from the Workspace list: untick "Is Hidden"); LiveryOS's own
  sections sit under the LiveryOS workspace, and Admin holds users and logs;
- signing in opens LiveryOS straight away (no "Select an app" screen);
- the desk calls ERPNext's records by LiveryOS's words (translations/en.csv:
  Sales Order -> Booking, Customer -> Client, Livery Ride -> Ride, ...).
Nothing is deleted.
"""

import frappe

LOGO = "/assets/livery_core/images/liveryos-mark.svg"

# ERPNext/Frappe workspaces with nothing a livery operator needs day to day.
HIDDEN_WORKSPACES = [
    "Home", "Buying", "Stock", "Assets", "Manufacturing", "Quality", "Projects",
    "Support", "Website", "ERPNext Integrations", "Build", "Tools",
    # 2026-12-31: the rest of ERPNext's sidebar; what LiveryOS needs from them is in its own sections.
    "Accounting", "Payables", "Receivables", "Financial Reports", "Selling", "CRM",
    "ERPNext Settings", "Integrations", "Users", "Welcome Workspace",
]


def _set_single(doctype, values):
    if not frappe.db.exists("DocType", doctype):
        return
    meta = frappe.get_meta(doctype)
    for field, value in values.items():
        if meta.has_field(field) and frappe.db.get_single_value(doctype, field) != value:
            frappe.db.set_single_value(doctype, field, value)


def apply():
    _set_single("Website Settings", {"app_name": "LiveryOS", "app_logo": LOGO, "favicon": LOGO, "splash_image": LOGO})
    _set_single("Navbar Settings", {"app_logo": LOGO})
    # allow_error_traceback=0: operators get the plain message, never a
    # Python traceback (it still goes to the Error Log for us).
    _set_single("System Settings", {"app_name": "LiveryOS", "enable_onboarding": 0,
                                    "allow_error_traceback": 0, "default_app": "livery_core"})
    for name in HIDDEN_WORKSPACES:
        if frappe.db.exists("Workspace", name):
            frappe.db.set_value("Workspace", name, "is_hidden", 1, update_modified=False)
    frappe.clear_cache()
