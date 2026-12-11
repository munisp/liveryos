"""Bench REST surface for driver extras (Phase AO-2).

    POST /api/method/livery_core.api.extras_api.capture_extra
    POST /api/method/livery_core.api.extras_api.ride_extras

Thin wrapper: FrappeExtrasRepo persists on the Livery Ride doc's
livery_extras JSON field; all rules live in api/contract.driver_capture_extra
(proven in pytest). Invoice projection: extras_invoice_lines returns the
ERPNext item rows for billing (item codes from site config
livery_extra_items = {"tolls": "…", "parking": "…", "waiting": "…"} —
fail-closed when unset).
"""

from __future__ import annotations

import json

import frappe  # noqa: PLC0415 — bench only, by definition

from ..dispatch.extras import to_invoice_lines
from . import contract


class FrappeExtrasRepo:
    def get_currency(self, tenant, ride_id):
        return frappe.db.get_value("Livery Ride", ride_id, "currency")

    def get_extras(self, tenant, ride_id):
        raw = frappe.db.get_value("Livery Ride", ride_id,
                                  "livery_extras") or "[]"
        return json.loads(raw)

    def append_extra(self, tenant, ride_id, extra):
        extras = self.get_extras(tenant, ride_id) + [extra]
        frappe.db.set_value("Livery Ride", ride_id, "livery_extras",
                            json.dumps(extras))


@frappe.whitelist(methods=["POST"])
def capture_extra(ride_id: str, kind: str, amount_minor: int = 0,
                  waiting_minutes: int = 0, waiting_rate_minor: int = 0,
                  note: str = "", receipt_ref: str = "") -> dict:
    return contract.driver_capture_extra(
        FrappeExtrasRepo(), tenant=frappe.local.site.split(".")[0],
        ride_id=ride_id, kind=kind, amount_minor=int(amount_minor or 0),
        waiting_minutes=int(waiting_minutes or 0),
        waiting_rate_minor=int(waiting_rate_minor or 0), note=note,
        receipt_ref=receipt_ref or None)


@frappe.whitelist(methods=["POST"])
def ride_extras(ride_id: str) -> dict:
    repo = FrappeExtrasRepo()
    tenant = frappe.local.site.split(".")[0]
    if repo.get_currency(tenant, ride_id) is None:
        return contract.err("not_found", f"no ride {ride_id}")
    extras = repo.get_extras(tenant, ride_id)
    return contract.ok({"ride_id": ride_id, "extras": extras,
                        "extras_total_minor": sum(e["amount_minor"]
                                                  for e in extras)})


@frappe.whitelist(methods=["POST"])
def extras_invoice_lines(ride_id: str) -> dict:
    """Billing step: the item rows for the Sales Invoice. Item codes come
    from site config livery_extra_items — fail-closed when unset."""
    repo = FrappeExtrasRepo()
    tenant = frappe.local.site.split(".")[0]
    if repo.get_currency(tenant, ride_id) is None:
        return contract.err("not_found", f"no ride {ride_id}")
    from ..dispatch.extras import Extra
    extras = [Extra(**e) for e in repo.get_extras(tenant, ride_id)]
    lines = to_invoice_lines(extras, item_codes=frappe.conf.get(
        "livery_extra_items") or {})
    return contract.ok({"ride_id": ride_id, "lines": lines})
