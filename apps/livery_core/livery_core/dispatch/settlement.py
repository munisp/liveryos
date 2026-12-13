"""Ride settlement follows the client's invoice.

A ride is SETTLED once the client's money is in: its Sales Order is fully
billed and every submitted invoice for that order is paid (outstanding 0).
Otherwise it is PENDING. Only settled rides count towards a driver's
instant payout (funds/instant_payouts.compute_eligible), so this is what
turns a paid invoice into money the chauffeur can draw.

Hooked on everything that pays or un-pays an invoice: Payment Entry and
Journal Entry submit/cancel, Sales Invoice submit (paid at the till) and
cancel. A failure here is logged and never blocks posting the payment:
the money record matters more than the ride flag, and `resync()` can
recompute every ride afterwards.
"""

from __future__ import annotations

from typing import Iterable

SETTLED = "SETTLED"
PENDING = "PENDING"


def is_settled(per_billed: float, invoices: Iterable[dict]) -> bool:
    """per_billed: the Sales Order's billed percentage. invoices: submitted
    invoices for the order, each {"outstanding_amount", "is_return"}.
    Credit notes (is_return) already lower the original's outstanding, so
    they are not checked themselves."""
    regular = [i for i in invoices if not i.get("is_return")]
    if not regular or float(per_billed or 0) < 99.99:
        return False
    return all(float(i.get("outstanding_amount") or 0) <= 0.005 for i in regular)


# ---------------- bench wiring ----------------

def _orders_for_invoices(frappe, invoices: "set[str]") -> "set[str]":
    if not invoices:
        return set()
    rows = frappe.get_all("Sales Invoice Item",
                          filters={"parent": ["in", sorted(invoices)]},
                          pluck="sales_order")
    return {r for r in rows if r}


def _sync_order(frappe, sales_order: str, reason: str) -> list:
    rides = frappe.get_all("Livery Ride", filters={"sales_order": sales_order},
                           fields=["name", "settlement_status"])
    if not rides:
        return []
    per_billed = frappe.db.get_value("Sales Order", sales_order, "per_billed") or 0
    parents = set(frappe.get_all("Sales Invoice Item",
                                 filters={"sales_order": sales_order, "docstatus": 1},
                                 pluck="parent"))
    invoices = frappe.get_all("Sales Invoice",
                              filters={"name": ["in", sorted(parents)], "docstatus": 1},
                              fields=["name", "outstanding_amount", "is_return"]) if parents else []
    target = SETTLED if is_settled(per_billed, invoices) else PENDING
    changed = []
    for r in rides:
        if (r.settlement_status or PENDING) == target:
            continue
        frappe.db.set_value("Livery Ride", r.name, "settlement_status", target)
        ride = frappe.get_doc("Livery Ride", r.name)
        ride.add_comment("Info", f"Settlement {target.lower()}: {reason}")
        changed.append(r.name)
    return changed


def _sync_invoices(invoices: "set[str]", reason: str) -> None:  # pragma: no cover — bench only
    import frappe  # noqa: PLC0415
    try:
        for so in sorted(_orders_for_invoices(frappe, invoices)):
            _sync_order(frappe, so, reason)
    except Exception:  # noqa: BLE001 — never block a payment on the ride flag
        frappe.log_error(title="Ride settlement sync failed")


# doc_events targets
def on_payment_entry(doc, method=None):  # pragma: no cover — bench only
    invs = {r.reference_name for r in (doc.get("references") or [])
            if r.reference_doctype == "Sales Invoice"}
    verb = "cancelled" if method == "on_cancel" else "posted"
    _sync_invoices(invs, f"payment {doc.name} {verb}")


def on_journal_entry(doc, method=None):  # pragma: no cover — bench only
    invs = {a.reference_name for a in (doc.get("accounts") or [])
            if a.reference_type == "Sales Invoice" and a.reference_name}
    verb = "cancelled" if method == "on_cancel" else "posted"
    _sync_invoices(invs, f"journal entry {doc.name} {verb}")


def on_sales_invoice(doc, method=None):  # pragma: no cover — bench only
    targets = {doc.name}
    if doc.get("is_return") and doc.get("return_against"):
        targets.add(doc.return_against)
    verb = "cancelled" if method == "on_cancel" else "submitted"
    _sync_invoices(targets, f"invoice {doc.name} {verb}")


def resync() -> dict:  # pragma: no cover — bench only
    """Recompute every ride (bench execute livery_core.dispatch.settlement.resync)."""
    import frappe  # noqa: PLC0415
    orders = {r for r in frappe.get_all("Livery Ride", pluck="sales_order") if r}
    changed = []
    for so in sorted(orders):
        changed += _sync_order(frappe, so, "recomputed")
    frappe.db.commit()
    return {"orders": len(orders), "changed": changed}
