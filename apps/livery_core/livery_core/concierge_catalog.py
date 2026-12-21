"""Concierge suppliers & experiences (Phase 103) — DDPortugal BRD §5.11.

CON-01: supplier profiles for non-transport services (contact, category,
        terms, status).
CON-02: bookable experiences (yacht, golf, restaurant, tours, VIP
        events) with pricing and availability rules.
CON-03: supplier cost, selling price and contribution per experience —
        same money discipline as transport: integer minor units,
        currencies never blended.
CON-04: cross-sell / add-on offers alongside transport bookings,
        recorded against booking and customer.

Scope honesty: a booking here is a CONFIRMED internal record. If a
supplier has no live integration, fulfillment is manual and the record
says so — no fake supplier confirmations (BRD §2.2: no booking
guarantee where no supplier integration exists).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum


class CatalogError(ValueError):
    pass


class SupplierStatus(str, Enum):
    ACTIVE = "active"
    SUSPENDED = "suspended"


SUPPLIER_CATEGORIES = frozenset({
    "yacht", "golf", "restaurant", "tour", "vip_event", "wellness",
    "other",
})


@dataclass(frozen=True)
class Supplier:
    supplier_id: str
    name: str
    category: str
    contact: str
    terms: str
    status: SupplierStatus = SupplierStatus.ACTIVE
    integrated: bool = False       # live API integration? honest flag

    def __post_init__(self):
        if self.category not in SUPPLIER_CATEGORIES:
            raise CatalogError(f"unknown supplier category {self.category!r}")
        if not self.supplier_id or not self.name:
            raise CatalogError("supplier id and name required")


@dataclass(frozen=True)
class Experience:
    experience_id: str
    supplier_id: str
    name: str
    description: str
    cost_minor: int                # what DDPortugal pays the supplier
    price_minor: int               # what the customer pays
    currency: str
    capacity_per_slot: int = 10
    available_weekdays: frozenset[int] = frozenset(range(7))

    def __post_init__(self):
        if self.cost_minor < 0 or self.price_minor < 0:
            raise CatalogError("money must be non-negative minor units")
        if self.price_minor < self.cost_minor:
            raise CatalogError(
                "price below supplier cost — negative-margin "
                "experiences need an explicit policy, not a data entry")
        if self.capacity_per_slot < 1:
            raise CatalogError("capacity must be >= 1")
        if not set(self.available_weekdays) <= set(range(7)):
            raise CatalogError("weekdays must be 0..6")
        object.__setattr__(self, "currency", self.currency.upper())

    def contribution_minor(self) -> int:
        return self.price_minor - self.cost_minor

    def margin_pct(self) -> Decimal:
        if self.price_minor == 0:
            return Decimal("0")
        return (Decimal(self.contribution_minor())
                / Decimal(self.price_minor) * 100
                ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class BookingStatus(str, Enum):
    CONFIRMED_INTERNAL = "confirmed_internal"     # manual fulfillment
    CONFIRMED_SUPPLIER = "confirmed_supplier"     # live integration ack


@dataclass(frozen=True)
class ExperienceBooking:
    booking_id: str
    experience_id: str
    customer_ref: str
    when: date
    party_size: int
    status: BookingStatus
    fulfillment_note: str


class Catalog:
    def __init__(self) -> None:
        self.suppliers: dict[str, Supplier] = {}
        self.experiences: dict[str, Experience] = {}
        self.bookings: list[ExperienceBooking] = []
        self.offers_presented: list[dict] = []

    # CON-01
    def register_supplier(self, s: Supplier) -> Supplier:
        if s.supplier_id in self.suppliers:
            raise CatalogError(f"duplicate supplier {s.supplier_id!r}")
        self.suppliers[s.supplier_id] = s
        return s

    def set_supplier_status(self, supplier_id: str,
                            status: SupplierStatus) -> Supplier:
        s = self.suppliers.get(supplier_id)
        if s is None:
            raise CatalogError(f"unknown supplier {supplier_id!r}")
        s = replace(s, status=SupplierStatus(status))
        self.suppliers[supplier_id] = s
        return s

    # CON-02
    def add_experience(self, e: Experience) -> Experience:
        if e.supplier_id not in self.suppliers:
            raise CatalogError(
                f"experience {e.experience_id!r} references unknown "
                f"supplier {e.supplier_id!r}")
        if e.experience_id in self.experiences:
            raise CatalogError(f"duplicate experience {e.experience_id!r}")
        self.experiences[e.experience_id] = e
        return e

    def book(self, *, booking_id: str, experience_id: str,
             customer_ref: str, when: date,
             party_size: int) -> ExperienceBooking:
        if any(b.booking_id == booking_id for b in self.bookings):
            raise CatalogError(f"duplicate booking {booking_id!r} — "
                               "idempotency keys are unique")
        e = self.experiences.get(experience_id)
        if e is None:
            raise CatalogError(f"unknown experience {experience_id!r}")
        s = self.suppliers[e.supplier_id]
        if s.status != SupplierStatus.ACTIVE:
            raise CatalogError(
                f"supplier {s.name!r} is {s.status.value} — cannot book")
        if when.weekday() not in e.available_weekdays:
            raise CatalogError(
                f"{e.name!r} not available on {when:%A}")
        if party_size < 1 or party_size > e.capacity_per_slot:
            raise CatalogError(
                f"party size {party_size} outside capacity "
                f"1..{e.capacity_per_slot}")
        if s.integrated:
            status = BookingStatus.CONFIRMED_SUPPLIER
            note = "confirmed via supplier integration"
        else:
            status = BookingStatus.CONFIRMED_INTERNAL
            note = ("internal confirmation only — manual fulfillment "
                    "with supplier required (no integration exists)")
        b = ExperienceBooking(booking_id, experience_id, customer_ref,
                              when, party_size, status, note)
        self.bookings.append(b)
        return b

    # CON-03
    def financial_outcome(self, booking_id: str) -> dict:
        b = next((x for x in self.bookings if x.booking_id == booking_id),
                 None)
        if b is None:
            raise CatalogError(f"unknown booking {booking_id!r}")
        e = self.experiences[b.experience_id]
        revenue = e.price_minor * b.party_size
        cost = e.cost_minor * b.party_size
        return {"booking_id": booking_id,
                "experience": e.name,
                "supplier_id": e.supplier_id,
                "currency": e.currency,
                "revenue_minor": revenue,
                "supplier_cost_minor": cost,
                "contribution_minor": revenue - cost,
                "margin_pct": e.margin_pct()}

    # CON-04
    def present_offer(self, *, offer_id: str, booking_ref: str,
                      customer_ref: str, experience_id: str) -> dict:
        if experience_id not in self.experiences:
            raise CatalogError(f"unknown experience {experience_id!r}")
        if any(o["offer_id"] == offer_id for o in self.offers_presented):
            raise CatalogError(f"duplicate offer {offer_id!r}")
        offer = {"offer_id": offer_id, "booking_ref": booking_ref,
                 "customer_ref": customer_ref,
                 "experience_id": experience_id}
        self.offers_presented.append(offer)
        return offer
