"""Breadcrumbs that follow LiveryOS's own sidebar (2026-12-31).

Frappe titles a record's breadcrumb with the first workspace of its module. LiveryOS's pages come from several
modules (its own Dispatch module, and ERPNext's Selling, Accounts, HR, Buying ...), whose first workspaces are
ERPNext's, now hidden. extend_bootinfo puts the LiveryOS workspaces first for every module behind a LiveryOS page,
so a ride, booking or invoice reads "LiveryOS > Booking", or "Money > Invoice" when opened from Money.
"""

import frappe

HOME = "LiveryOS"
# Each sidebar section and its pages, in tab order. The desk script (public/js/liveryos-desk-2.js) shows these as
# tabs across the top of every list in the section, and opens a section straight on its first tab.
TABS = {
    "Rides and bookings": [("Rides", "Livery Ride"), ("Bookings", "Sales Order"), ("Travellers", "Livery Traveler"),
                           ("Lost & found", "Livery Lost Found")],
    "Chauffeurs and fleet": [("Chauffeurs", "Driver"), ("Driver documents", "Livery Driver Document"), ("Cars", "Vehicle")],
    "Money": [("Invoices", "Sales Invoice"), ("Payments", "Payment Entry"), ("Driver payouts", "Livery Payout Batch"),
              ("Instant payouts", "Livery Instant Payout"), ("Partner settlements", "Livery Farm Settlement")],
    "Clients and partners": [("Clients", "Customer"), ("Affiliate partners", "Supplier"), ("Leads", "Lead")],
    "Admin": [("Users", "User"), ("Event outbox", "Livery Event Outbox"), ("Error log", "Error Log"), ("Company", "Company")],
}
SECTIONS = list(TABS)
DOCTYPES = [dt for tabs in TABS.values() for _, dt in tabs]


def liveryos_first(module_wise, modules, ours):
    """module_wise: {module: [workspace, ...]}. Returns a copy with `ours` first (in order) for each of `modules`."""
    out = {m: list(ws) for m, ws in (module_wise or {}).items()}
    for m in modules:
        rest = [w for w in out.get(m, []) if w not in ours]
        out[m] = list(ours) + rest
    return out


def tab_sections(can_read):
    """The sections with the tabs this user may open. can_read(doctype) -> bool. Sections with no tab are left out."""
    out = []
    for section, tabs in TABS.items():
        mine = [{"label": label, "doctype": dt} for label, dt in tabs if can_read(dt)]
        if mine:
            out.append({"section": section, "tabs": mine})
    return out


def extend_bootinfo(bootinfo):
    bootinfo["liveryos_tabs"] = tab_sections(lambda dt: bool(frappe.has_permission(dt, "read")))
    ours = [w for w in [HOME, *SECTIONS] if frappe.db.exists("Workspace", w)]
    if not ours:
        return
    modules = set()
    for dt in DOCTYPES:
        m = frappe.db.get_value("DocType", dt, "module")
        if m:
            modules.add(m)
    bootinfo["module_wise_workspaces"] = liveryos_first(bootinfo.get("module_wise_workspaces"), sorted(modules), ours)
