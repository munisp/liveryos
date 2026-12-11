"""Promotions / coupon codes (Phase AN-1; GA parity gap).

GA passengers book with coupons; migrated tenants bring active promo
campaigns with them. A promo applies AFTER the rule engine (rules price
the service; promos discount the price) and lands in the quote trace as
an AppliedRule with model="promo" — the explainability property holds
for discounts too: every reduced quote says exactly which code did it.

Hard rules:
- Flat discounts are CURRENCY-FENCED: an NGN voucher never touches an
  EUR quote (the platform never blends currencies — promos included).
- A discount can zero a quote (a full-comp ride is a business decision)
  but never take it negative.
- Validity windows, global use caps and per-customer caps are enforced
  at validation time; a used-up or expired code is refused loudly.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum
from typing import Optional, Protocol

from .engine import AppliedRule, Quote


class PromoError(ValueError):
    pass


class PromoKind(str, Enum):
    PERCENT = "percent"           # value = percent off (0 < v <= 100)
    FLAT_MINOR = "flat_minor"     # value = absolute minor units off


@dataclass(frozen=True)
class PromoCode:
    code: str
    tenant: str
    kind: PromoKind
    value: int                    # percent (1-100) or minor units
    currency: Optional[str] = None       # REQUIRED for FLAT_MINOR
    valid_from: Optional[datetime] = None
    valid_until: Optional[datetime] = None
    max_uses: Optional[int] = None       # global cap across all customers
    per_customer_limit: int = 1          # default: one use per customer
    service_classes: tuple = ()          # empty = all classes


class PromoStore(Protocol):
    def by_code(self, tenant: str, code: str) -> Optional[PromoCode]: ...
    def total_uses(self, tenant: str, code: str) -> int: ...
    def customer_uses(self, tenant: str, code: str, customer: str) -> int: ...
    def record_use(self, tenant: str, code: str, customer: str,
                   quote_id: str) -> None: ...


class InMemoryPromoStore:
    def __init__(self):
        self._codes: dict = {}
        self._uses: list = []

    def put(self, promo: PromoCode) -> None:
        self._codes[(promo.tenant, promo.code)] = promo

    def by_code(self, tenant, code):
        return self._codes.get((tenant, code))

    def total_uses(self, tenant, code):
        return sum(1 for u in self._uses if u[:2] == (tenant, code))

    def customer_uses(self, tenant, code, customer):
        return sum(1 for u in self._uses if u[:3] == (tenant, code, customer))

    def record_use(self, tenant, code, customer, quote_id):
        self._uses.append((tenant, code, customer, quote_id))


def validate_promo(store: PromoStore, *, tenant: str, code: str,
                   customer: str, currency: str, service_class: str = "",
                   now: Optional[datetime] = None) -> PromoCode:
    """Resolve + validate a presented code. Every doubt refuses loudly."""
    now = now or datetime.now(timezone.utc)
    promo = store.by_code(tenant, code)
    if promo is None:
        raise PromoError(f"unknown promo code {code!r}")
    if promo.valid_from is not None and now < promo.valid_from:
        raise PromoError(f"promo {code!r} not active until "
                         f"{promo.valid_from.isoformat()}")
    if promo.valid_until is not None and now >= promo.valid_until:
        raise PromoError(f"promo {code!r} expired {promo.valid_until.isoformat()}")
    if promo.max_uses is not None and \
            store.total_uses(tenant, code) >= promo.max_uses:
        raise PromoError(f"promo {code!r} is fully redeemed")
    if store.customer_uses(tenant, code, customer) >= promo.per_customer_limit:
        raise PromoError(f"promo {code!r} already used by this customer")
    if promo.service_classes and service_class not in promo.service_classes:
        raise PromoError(f"promo {code!r} does not apply to {service_class!r}")
    if promo.kind is PromoKind.FLAT_MINOR:
        if not promo.currency:
            raise PromoError("flat promo without a currency is a config "
                             "bug — refuse, never guess")
        if promo.currency != currency:
            raise PromoError(
                f"promo {code!r} is {promo.currency} — cannot discount a "
                f"{currency} quote (currencies never blend)")
    return promo


def apply_promo(quote: Quote, promo: PromoCode) -> Quote:
    """Discount the priced quote; the code lands in the trace."""
    if promo.kind is PromoKind.PERCENT:
        if not (0 < promo.value <= 100):
            raise PromoError("percent promo must be 1-100")
        discount = int((Decimal(quote.final_minor) * promo.value / 100)
                       .quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    else:
        if promo.value <= 0:
            raise PromoError("flat promo must be positive minor units")
        discount = promo.value
    discount = min(discount, quote.final_minor)   # floor at zero
    quote.applied.append(AppliedRule(rule=f"promo:{promo.code}",
                                     model="promo", delta_minor=-discount))
    quote.final_minor -= discount
    return quote
