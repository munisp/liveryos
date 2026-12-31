"""List and link display for the back office (after_migrate, safe to repeat; 2026-12-31 manual fixes).

- Links to a chauffeur show the chauffeur's name, not the HR-DRI-... id (Driver's title is full_name).
- The Users list no longer keeps Frappe's starting "active users only" filter in people's saved list
  settings; a filter someone chose themselves is left alone.
"""

import json

DEFAULT_USER_FILTER = [["User", "enabled", "=", 1, False]]


def without_default_user_filter(data: str) -> "str | None":
    """New saved-settings JSON with Frappe's starting User filter removed, or None if nothing to change."""
    try:
        settings = json.loads(data or "{}")
    except ValueError:
        return None
    lst = settings.get("List") if isinstance(settings, dict) else None
    if not isinstance(lst, dict) or lst.get("filters") != DEFAULT_USER_FILTER:
        return None
    lst["filters"] = []
    return json.dumps(settings)


def apply():  # pragma: no cover — bench only
    import frappe  # noqa: PLC0415
    from frappe.custom.doctype.property_setter.property_setter import make_property_setter  # noqa: PLC0415
    if frappe.get_meta("Driver").title_field and not frappe.get_meta("Driver").show_title_field_in_link:
        make_property_setter("Driver", None, "show_title_field_in_link", 1, "Check",
                             for_doctype=True, validate_fields_for_doctype=False)
    for user, data in frappe.db.sql("select user, data from __UserSettings where doctype='User'"):
        new = without_default_user_filter(data)
        if new is not None:
            frappe.db.sql("update __UserSettings set data=%s where user=%s and doctype='User'", (new, user))
            frappe.cache.hdel("_user_settings", f"User::{user}")
    frappe.db.commit()
