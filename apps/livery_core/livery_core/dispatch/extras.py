"""Driver-reported extras (Phase AN-2; GA parity gap).

GA chauffeurs add tolls, parking and waiting time before ending the job;
those flow into the final invoice. This module is the framework-free
core: capture, validation, and the ERPNext invoice line projection.

Hard rules:
- Integer minor units only; currency must equal the booking currency —
  a driver can never type a different currency into an invoice.
- Waiting time is COMPUTED (minutes x rate-per-minute), never typed —
  a typed waiting amount is an honesty bug, not a feature.
- Tolls/parking above the receipt threshold require a receipt reference
  (photo upload ref); small cash tolls are allowed without one but the
  threshold is per-market config, not a constant buried in code.
- One extra per kind per ride unless the kind is repeatable (tolls on a
  multi-stop trip are).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

TOLLS = "tolls"
PARKING = "parking"
WAITING = "waiting"
EXTRA_KINDS = (TOLLS, PARKING, WAITING)

REPEATABLE = {TOLLS}                  # multi-stop trips collect several
DEFAULT_RECEIPT_THRESHOLD_MINOR = 5000   # €50 / ₦5,000-equivalent floor


class ExtrasError(ValueError):
    pass


@dataclass(frozen=True)
class Extra:
    kind: str
    amount_minor: int
    currency: str
    note: str = ""
    receipt_ref: Optional[str] = None
    waiting_minutes: Optional[int] = None   # provenance for WAITING rows


def waiting_extra(*, minutes: int, rate_per_minute_minor: int,
                  currency: str, note: str = "") -> Extra:
    """The ONLY way to build a waiting extra — computed, with provenance."""
    if minutes <= 0:
        raise ExtrasError("waiting minutes must be positive")
    if rate_per_minute_minor <= 0:
        raise ExtrasError("waiting rate must be positive minor units — "
                          "an unpriced minute policy is a config bug")
    return Extra(kind=WAITING, amount_minor=minutes * rate_per_minute_minor,
                 currency=currency, note=note, waiting_minutes=minutes)


def cash_extra(*, kind: str, amount_minor: int, currency: str,
               note: str = "", receipt_ref: Optional[str] = None,
               receipt_threshold_minor: int = DEFAULT_RECEIPT_THRESHOLD_MINOR
               ) -> Extra:
    """Tolls/parking — typed amounts with a receipt gate."""
    if kind not in (TOLLS, PARKING):
        raise ExtrasError(f"{kind!r} is not a cash extra — waiting time "
                          "is computed via waiting_extra()")
    if amount_minor <= 0:
        raise ExtrasError("extra amount must be positive minor units")
    if amount_minor > receipt_threshold_minor and not receipt_ref:
        raise ExtrasError(
            f"{kind} over {receipt_threshold_minor} minor requires a "
            "receipt reference — large extras without evidence are how "
            "driver-passenger disputes start")
    return Extra(kind=kind, amount_minor=amount_minor, currency=currency,
                 note=note, receipt_ref=receipt_ref)


def validate_extras(extras: list, *, booking_currency: str) -> list:
    """Cross-checks a capture batch against the booking."""
    if not booking_currency:
        raise ExtrasError("booking currency required for validation")
    seen = set()
    for e in extras:
        if e.kind not in EXTRA_KINDS:
            raise ExtrasError(f"unknown extra kind {e.kind!r}")
        if e.currency != booking_currency:
            raise ExtrasError(
                f"extra currency {e.currency} != booking currency "
                f"{booking_currency} — refused (currencies never blend)")
        if e.amount_minor <= 0:
            raise ExtrasError("extra amount must be positive")
        if e.kind in seen and e.kind not in REPEATABLE:
            raise ExtrasError(f"duplicate {e.kind} extra on one ride")
        seen.add(e.kind)
    return extras


def extras_total(extras: list) -> int:
    return sum(e.amount_minor for e in extras)


def to_invoice_lines(extras: list, *, item_codes: dict) -> list:
    """Project extras onto ERPNext Sales Invoice item rows. item_codes
    maps kind -> service Item master code (site config livery_extra_items);
    a missing mapping is a loud config error, not a skipped line."""
    lines = []
    for e in extras:
        code = item_codes.get(e.kind)
        if not code:
            raise ExtrasError(f"no item code configured for {e.kind!r} — "
                              "extras must land on real invoice lines")
        label = e.kind if e.kind != WAITING else \
            f"waiting time ({e.waiting_minutes} min)"
        lines.append({"item_code": code, "qty": 1,
                      "rate": e.amount_minor / 100,
                      "description": f"{label}: {e.note}".rstrip(": ")})
    return lines
