"""Roles LiveryOS needs on every site (after_migrate, idempotent)."""

BRIDGE_ROLE = "Livery Bridge"   # service accounts calling partner_sync_api


def apply():  # pragma: no cover — bench only
    import frappe  # noqa: PLC0415
    if not frappe.db.exists("Role", BRIDGE_ROLE):
        frappe.get_doc({"doctype": "Role", "role_name": BRIDGE_ROLE,
                        "desk_access": 0}).insert(ignore_permissions=True)
        frappe.db.commit()
