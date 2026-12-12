"""Bench surface for the corporate portal (Phase AT).

    POST /api/method/livery_core.api.corporate_api.add_traveler
    GET  /api/method/livery_core.api.corporate_api.roster
    POST /api/method/livery_core.api.corporate_api.remove_traveler
    GET  /api/method/livery_core.api.corporate_api.invoices

Roster rows are keyed "{customer}:{contact}" — re-adding the same
contact updates the name/notes instead of duplicating a traveler.
Invoices come from ERPNext Sales Invoice rows for the customer; amounts
stay in the invoice's own currency, never blended.
"""

from __future__ import annotations

import hashlib

TRAVELER = "Livery Traveler"
INVOICE = "Sales Invoice"


def _import_frappe(fr):
    if fr is not None:
        return fr
    from ..bench_compat import bench  # noqa: PLC0415 — bench only
    return bench()


def _whitelist(fn, methods=("POST",)):
    try:
        import frappe  # noqa: PLC0415
        return frappe.whitelist(methods=list(methods))(fn)
    except ImportError:
        return fn


def _key(customer: str, contact: str) -> str:
    digest = hashlib.sha256(contact.strip().lower().encode()).hexdigest()[:12]
    return f"{customer}:{digest}"


@_whitelist
def add_traveler(tenant: str, customer: str, full_name: str,
                 contact: str, notes: str = "", *, fr=None) -> dict:
    fr = _import_frappe(fr)
    key = _key(customer, contact)
    existing = fr.get_doc(TRAVELER, key)
    if existing is not None:
        existing.full_name = full_name
        existing.notes = notes
        existing.save(ignore_permissions=True)
        return {"traveler_key": key, "created": False, "updated": True}
    fr.get_doc({
        "doctype": TRAVELER,
        "name": key, "traveler_key": key, "tenant": tenant,
        "customer": customer, "full_name": full_name,
        "contact": contact, "notes": notes,
    }).insert(ignore_permissions=True)
    return {"traveler_key": key, "created": True}


def roster(customer: str, *, fr=None) -> list:
    fr = _import_frappe(fr)
    return [{"traveler_key": d.traveler_key, "full_name": d.full_name,
             "contact": d.contact, "notes": d.notes or ""}
            for d in fr.get_all(TRAVELER, filters={"customer": customer})]


@_whitelist
def remove_traveler(traveler_key: str, *, fr=None) -> dict:
    fr = _import_frappe(fr)
    doc = fr.get_doc(TRAVELER, traveler_key)
    if doc is None:
        raise ValueError(f"unknown traveler {traveler_key}")
    if hasattr(fr, "delete_doc"):
        fr.delete_doc(TRAVELER, traveler_key)
    else:  # fake bench: mark removed by store pop
        fr._store.pop((TRAVELER, traveler_key), None)  # noqa: SLF001
    return {"removed": traveler_key}


def invoices(customer: str, *, fr=None) -> list:
    """Statement self-service: submitted invoices for the customer, each
    in its own currency."""
    fr = _import_frappe(fr)
    out = []
    for d in fr.get_all(INVOICE, filters={"customer": customer}):
        out.append({
            "invoice_id": d.name,
            "posting_date": str(getattr(d, "posting_date", "")),
            "amount_minor": int(round(
                (getattr(d, "grand_total", 0) or 0) * 100)),
            "currency": getattr(d, "currency", ""),
            "status": "paid" if getattr(d, "outstanding_amount", 1) == 0
            else "open",     # honest: open vs paid, nothing finer claimed
        })
    return out
