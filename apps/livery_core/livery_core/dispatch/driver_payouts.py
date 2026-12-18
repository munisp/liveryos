"""Driver payout details: checked with the bank when they change (Driver.validate hook).

Portugal: Verification of Payee on the IBAN (exact match needed before SEPA Instant pays), or the MB WAY number format.
Nigeria: NIBSS NIP name enquiry on the NUBAN. The result is shown on the Driver as livery_payout_check; a failed or
unavailable check never blocks saving the record (payouts re-check before money moves).
"""
from __future__ import annotations

PAYOUT_FIELDS = ("livery_payout_rail", "livery_payout_account_name", "livery_payout_iban",
                 "livery_payout_mbway_phone", "livery_payout_bank_code", "livery_payout_account_number")


def validate(doc, method=None, *, rails=None):
    from ..adapters.payments.hub_payouts import HubPayouts, PayoutDestination  # noqa: PLC0415
    changed = getattr(doc, "has_value_changed", None)
    if changed is not None and not any(changed(f) for f in PAYOUT_FIELDS) and getattr(doc, "livery_payout_check", None):
        return
    if not getattr(doc, "livery_payout_rail", None):
        doc.livery_payout_check = ""
        return
    rails = rails if rails is not None else HubPayouts.from_env()
    if rails is None:
        doc.livery_payout_check = "Not checked: no payout rails service is configured."
        return
    try:
        doc.livery_payout_check = rails.check_payee(PayoutDestination.from_driver(doc))["message"]
    except Exception as e:  # never block saving a driver on a bank check
        doc.livery_payout_check = f"Not checked: {e}"
