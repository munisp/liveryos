"""Partner sync — the BI-DIRECTIONAL half of the CE seam (Phase AM).

The bridge (bridge/partner_http.py) is the edge CE talks to. This module
is what makes ERPNext a participant instead of a bystander:

    CE farm-in (quote→booking)
        └─► sync_farm_in_booking: Livery Ride (direction=farm_in)
            + draft Sales Order, linked by livery_booking_id
    Ops assign/settle (bridge ops edge)
        └─► apply_ops_assign / apply_ops_settle: the SAME Livery Ride
            walks the legal transition graph — ERPNext reflects reality
    Bench billing (Payment Entry on a synced Sales Invoice)
        └─► billing_events emits invoice.paid carrying livery_booking_id
            → outbox → CE projection settles the farm-in

    …and the reverse direction: a booking created natively in ERPNext
    (Sales Order submit) emits booking.created through the same outbox,
    so CE sees bench-originated lifecycles too.

Idempotency: every sync keys on livery_booking_id — a CE retry finds the
existing records, never duplicates. Framework-free: the frappe module is
injected (fake in tests), and configuration is fail-closed.
"""

from __future__ import annotations

from typing import Optional

from ..dispatch.doctype.livery_ride.livery_ride import transition_path


class SyncNotConfigured(RuntimeError):
    """Site config missing — refuse to guess Customer/Item masters."""


def _import_frappe(fr):
    if fr is not None:
        return fr
    from ..bench_compat import bench  # noqa: PLC0415 — bench only
    return bench()


def _conf(fr, currency: str = "") -> "tuple[str, str]":
    """(farm-in Customer, service Item). Both must exist as masters;
    guessing them is how phantom revenue enters the ledger. ERPNext ties a
    customer to one receivable currency, so a market billed in another
    currency names its own customer: livery_farm_in_customers =
    {"EUR": "..."}; other currencies use livery_farm_in_customer."""
    by_currency = fr.conf.get("livery_farm_in_customers") or {}
    customer = (by_currency.get(currency) if isinstance(by_currency, dict) else "") \
        or fr.conf.get("livery_farm_in_customer") or ""
    customer = customer.strip()
    item = (fr.conf.get("livery_farm_in_item") or "").strip()
    if not customer or not item:
        raise SyncNotConfigured(
            "livery_farm_in_customer / livery_farm_in_item unset in site "
            "config — farm-in sync refuses to invent masters")
    return customer, item


def _company_for(fr, tenant: str, currency: str = "") -> str:
    """ERPNext company that runs a tenant's rides. A tenant in another
    country books under its own company (livery_tenant_companies =
    {"lisboa_prime": "..."}). A fleet Concierge set up for one of its
    businesses has no entry there, so it goes by its currency
    (livery_currency_companies = {"EUR": "..."}); others use the site's
    default company."""
    for key, conf in ((tenant, "livery_tenant_companies"),
                      ((currency or "").upper(), "livery_currency_companies")):
        table = fr.conf.get(conf) or {}
        if key and isinstance(table, dict) and (table.get(key) or "").strip():
            return table[key].strip()
    return ""


def _find_ride(fr, booking_id: str) -> Optional[str]:
    rows = fr.get_all("Livery Ride",
                      filters={"livery_booking_id": booking_id},
                      pluck="name")
    return rows[0] if rows else None


def to_site_local(pickup_at: str, tz_name: str) -> str:
    """Partner pickup time -> the bench's "YYYY-MM-DD HH:MM:SS" in the
    site's timezone. A zone-less value is taken as already site-local."""
    if not pickup_at:
        return ""
    from datetime import datetime  # noqa: PLC0415
    from zoneinfo import ZoneInfo  # noqa: PLC0415
    dt = datetime.fromisoformat(pickup_at.replace("Z", "+00:00"))
    if dt.tzinfo is not None:
        dt = dt.astimezone(ZoneInfo(tz_name)).replace(tzinfo=None)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def sync_farm_in_booking(*, booking_id: str, tenant: str, quote_id: str,
                         amount_minor: int, currency: str,
                         correlation_id: str = "", pickup_at: str = "",
                         pickup_address: str = "", dropoff_address: str = "",
                         fr=None) -> dict:
    """CE-farmed booking -> Livery Ride + draft Sales Order (idempotent).

    pickup_at ("YYYY-MM-DD HH:MM:SS") is the partner's pickup time; without
    one the ride is booked for now. ERPNext needs the order's delivery date
    and the ride needs a pickup time, so neither may be empty.
    pickup_address / dropoff_address are the partner's own text for the
    trip, so ops see where to go without opening Concierge.

    Returns {"ride": name, "sales_order": name, "created": bool}."""
    fr = _import_frappe(fr)
    existing = _find_ride(fr, booking_id)
    if existing is not None:
        ride = fr.get_doc("Livery Ride", existing)
        return {"ride": ride.name, "sales_order": ride.sales_order,
                "created": False}
    customer, item = _conf(fr, currency)
    if not pickup_at:
        from datetime import datetime  # noqa: PLC0415
        pickup_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    company = _company_for(fr, tenant, currency)
    so = fr.get_doc({
        "doctype": "Sales Order",
        **({"company": company} if company else {}),
        "customer": customer,
        "currency": currency,
        "delivery_date": pickup_at[:10],
        "livery_booking_id": booking_id,
        "items": [{"item_code": item, "qty": 1,
                   "rate": amount_minor / 100}],
    })
    so.insert(ignore_permissions=True)
    ride = fr.get_doc({
        "doctype": "Livery Ride",
        "sales_order": so.name,
        "status": "QUOTED",
        "service_class": "farm_in",
        "pickup_at": pickup_at,
        "pickup_address": pickup_address,
        "dropoff_address": dropoff_address,
        "currency": currency,
        "quoted_minor": amount_minor,
        "direction": "farm_in",
        "livery_booking_id": booking_id,
        "livery_quote_id": quote_id,
        "livery_tenant": tenant,
        "livery_correlation_id": correlation_id,
    })
    ride.insert(ignore_permissions=True)
    return {"ride": ride.name, "sales_order": so.name, "created": True}


def apply_ops_assign(*, booking_id: str, driver_id: str,
                     vehicle_plate: str, fr=None) -> dict:
    """Bridge ops assign -> ride walks QUOTED→ASSIGNED with the driver."""
    fr = _import_frappe(fr)
    name = _find_ride(fr, booking_id)
    if name is None:
        raise LookupError(f"no ride for booking {booking_id!r} — farm-in "
                          "sync must run first")
    ride = fr.get_doc("Livery Ride", name)
    if ride.status == "QUOTED":
        ride.status = "ASSIGNED"
    ride.driver = driver_id
    ride.vehicle = vehicle_plate
    ride.save(ignore_permissions=True)
    return {"ride": ride.name, "status": ride.status}


def apply_ops_settle(*, booking_id: str, invoice_id: str,
                     fr=None) -> dict:
    """Bridge ops settle -> ride walks the legal path to INVOICED.

    A farmed-in ride typically sits at ASSIGNED when the invoice lands;
    transition_path walks ASSIGNED→EN_ROUTE→AT_PICKUP→IN_PROGRESS→
    COMPLETED→INVOICED — never an illegal jump."""
    fr = _import_frappe(fr)
    name = _find_ride(fr, booking_id)
    if name is None:
        raise LookupError(f"no ride for booking {booking_id!r}")
    ride = fr.get_doc("Livery Ride", name)
    path = transition_path(ride.status, "INVOICED")
    if path is None:
        raise ValueError(f"ride {ride.name} in {ride.status} can never "
                         "reach INVOICED (cancelled/no-show)")
    for step in path:
        ride.status = step
        ride.save(ignore_permissions=True)   # each hop is a legal, validated step
    ride.livery_invoice_id = invoice_id
    ride.save(ignore_permissions=True)
    return {"ride": ride.name, "status": ride.status, "path": path}
