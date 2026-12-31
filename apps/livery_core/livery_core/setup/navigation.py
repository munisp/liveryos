"""Breadcrumbs that follow LiveryOS's own sidebar (2026-12-31).

Frappe titles a record's breadcrumb with the first workspace of its module. LiveryOS's pages come from several
modules (its own Dispatch module, and ERPNext's Selling, Accounts, HR, Buying ...), whose first workspaces are
ERPNext's, now hidden. extend_bootinfo puts the LiveryOS workspaces first for every module behind a LiveryOS page,
so a ride, booking or invoice reads "LiveryOS > Booking", or "Money > Invoice" when opened from Money.
"""

import frappe

HOME = "LiveryOS"
SECTIONS = ["Rides and bookings", "Chauffeurs and fleet", "Money", "Clients and partners", "Admin"]
DOCTYPES = ["Livery Ride", "Sales Order", "Livery Traveler", "Livery Lost Found", "Driver", "Livery Driver Document",
            "Vehicle", "Sales Invoice", "Payment Entry", "Livery Payout Batch", "Livery Instant Payout",
            "Livery Farm Settlement", "Customer", "Supplier", "Lead", "User", "Livery Event Outbox", "Error Log", "Company"]


def liveryos_first(module_wise, modules, ours):
    """module_wise: {module: [workspace, ...]}. Returns a copy with `ours` first (in order) for each of `modules`."""
    out = {m: list(ws) for m, ws in (module_wise or {}).items()}
    for m in modules:
        rest = [w for w in out.get(m, []) if w not in ours]
        out[m] = list(ours) + rest
    return out


def extend_bootinfo(bootinfo):
    ours = [w for w in [HOME, *SECTIONS] if frappe.db.exists("Workspace", w)]
    if not ours:
        return
    modules = set()
    for dt in DOCTYPES:
        m = frappe.db.get_value("DocType", dt, "module")
        if m:
            modules.add(m)
    bootinfo["module_wise_workspaces"] = liveryos_first(bootinfo.get("module_wise_workspaces"), sorted(modules), ours)
