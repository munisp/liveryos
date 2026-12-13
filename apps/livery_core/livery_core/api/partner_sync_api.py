"""Bench REST surface for partner sync (Phase AM) — thin wrappers only.

Deployments where the CE bridge runs beside the bench (rather than as
the standalone WSGI edge) call these over Frappe's REST:

    POST /api/method/livery_core.api.partner_sync_api.farm_in
    POST /api/method/livery_core.api.partner_sync_api.ops_assign
    POST /api/method/livery_core.api.partner_sync_api.ops_settle
    GET  /api/method/livery_core.api.partner_sync_api.outbox_stats

Auth is Frappe's normal api_key:api_secret pair (bench-managed), and the
caller must hold the "Livery Bridge" role (or System Manager): the sync
writes ignore document permissions, so "any signed-in user" is not
enough. Every function is otherwise a one-line delegation to the framework-free partner_sync /
frappe_outbox logic the tests already prove.
"""

from __future__ import annotations

import frappe  # noqa: PLC0415 — bench only, by definition

from ..adapters import frappe_outbox
from ..setup.roles import BRIDGE_ROLE
from . import partner_sync


def _bridge_only() -> None:
    frappe.only_for([BRIDGE_ROLE, "System Manager"])


@frappe.whitelist(methods=["POST"])
def farm_in(booking_id: str, tenant: str, quote_id: str,
            amount_minor: int, currency: str,
            correlation_id: str = "", pickup_at: str = "",
            pickup_address: str = "", dropoff_address: str = "") -> dict:
    _bridge_only()
    return partner_sync.sync_farm_in_booking(
        booking_id=booking_id, tenant=tenant, quote_id=quote_id,
        amount_minor=int(amount_minor), currency=currency,
        correlation_id=correlation_id,
        pickup_address=pickup_address, dropoff_address=dropoff_address,
        pickup_at=partner_sync.to_site_local(
            pickup_at, frappe.utils.get_system_timezone()))


@frappe.whitelist(methods=["POST"])
def ops_assign(booking_id: str, driver_id: str, vehicle_plate: str) -> dict:
    _bridge_only()
    return partner_sync.apply_ops_assign(
        booking_id=booking_id, driver_id=driver_id,
        vehicle_plate=vehicle_plate)


@frappe.whitelist(methods=["POST"])
def ops_settle(booking_id: str, invoice_id: str) -> dict:
    _bridge_only()
    return partner_sync.apply_ops_settle(booking_id=booking_id,
                                         invoice_id=invoice_id)


@frappe.whitelist(methods=["GET"])
def outbox_stats() -> dict:
    _bridge_only()
    return frappe_outbox.stats()
