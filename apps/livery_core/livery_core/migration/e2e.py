"""Whole-tenant migration rehearsal (Phase 81) — the Gate-1 dress
rehearsal as ONE executable verdict.

run_rehearsal covers bookings. A real tenant migration has three data
planes, and a go decision that ignores two of them is not a rehearsal:

    bookings   -> run_rehearsal (completeness, import, idempotency,
                  delta, parallel-run reconcile nights)
    drivers    -> import_drivers (masters, compliance computed at load)
    affiliates -> import_affiliates (Supplier masters, farm vocabulary)

plus the supply-plane idempotency proofs (re-run every loader against
its own output) and the cutover gate. Every check is NAMED — a silent
pass is worthless at Gate 1.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .masters import MastersReport, import_drivers
from .reconcile import cutover_gate
from .rehearsal import RehearsalResult, run_rehearsal
from .supply import SupplyReport, import_affiliates


@dataclass
class TenantReadiness:
    tenant: str
    bookings: RehearsalResult
    drivers: MastersReport
    affiliates: SupplyReport
    drivers_rerun: MastersReport
    affiliates_rerun: SupplyReport
    gate: dict
    checks: dict = field(default_factory=dict)

    @property
    def verdict(self) -> str:
        return "GO" if all(self.checks.values()) else "NO-GO"

    def summary(self) -> dict:
        """The named-check evidence trail — what passed, what blocked."""
        return {
            "tenant": self.tenant,
            "verdict": self.verdict,
            "checks": self.checks,
            "bookings": {
                "verdict": self.bookings.verdict,
                "clean_nights": self.bookings.clean_nights,
                "delta": self.bookings.delta,
                "completeness": self.bookings.completeness["verdict"],
            },
            "drivers": {
                "created": self.drivers.created,
                "quarantined": len(self.drivers.quarantined),
            },
            "affiliates": {
                "created": self.affiliates.created,
                "quarantined": len(self.affiliates.quarantined),
            },
            "cutover_gate": self.gate,
        }


def rehearse_tenant(*, tenant: str, market: str,
                    booking_rows_full: list[dict],
                    booking_rows_delta: list[dict],
                    driver_rows: list[dict],
                    affiliate_rows: list[dict],
                    native_bookings: Optional[list] = None,
                    clean_nights_required: int = 7,
                    simulate_nights: int = 7,
                    fr=None) -> TenantReadiness:
    """Dress-rehearse one GA tenant's whole migration. The same call runs
    against a real export at Gate 1 — synthetic in tests, production rows
    in the pilot."""
    # 1. bookings plane
    bookings = run_rehearsal(
        booking_rows_full, booking_rows_delta, tenant=tenant,
        native_bookings=native_bookings,
        clean_nights_required=clean_nights_required,
        simulate_nights=simulate_nights)

    # 2. supply planes — against the (fake or real) frappe site
    drivers = import_drivers(driver_rows, tenant=tenant, market=market,
                             batch_id="rehearsal-drivers", fr=fr)
    affiliates = import_affiliates(affiliate_rows, tenant=tenant,
                                   market=market,
                                   batch_id="rehearsal-affiliates", fr=fr)

    # 3. supply idempotency proofs — re-run against own output
    drivers_rerun = import_drivers(driver_rows, tenant=tenant, market=market,
                                   batch_id="rehearsal-drivers-2", fr=fr)
    affiliates_rerun = import_affiliates(affiliate_rows, tenant=tenant,
                                         market=market,
                                         batch_id="rehearsal-affiliates-2",
                                         fr=fr)

    gate = cutover_gate(bookings.reports, clean_nights_required)

    res = TenantReadiness(
        tenant=tenant, bookings=bookings, drivers=drivers,
        affiliates=affiliates, drivers_rerun=drivers_rerun,
        affiliates_rerun=affiliates_rerun, gate=gate)

    res.checks["bookings_plane"] = bookings.verdict == "GO"
    res.checks["cutover_gate"] = gate["go"]
    res.checks["drivers_loaded"] = (
        drivers.created > 0 or drivers.skipped_existing > 0)
    res.checks["drivers_quarantine_clean"] = not drivers.quarantined
    res.checks["drivers_idempotent"] = (
        drivers_rerun.created == 0
        and drivers_rerun.skipped_existing ==
        drivers.created + drivers.skipped_existing)
    res.checks["affiliates_loaded"] = (
        affiliates.created > 0 or affiliates.skipped_existing > 0)
    res.checks["affiliates_quarantine_clean"] = not affiliates.quarantined
    res.checks["affiliates_idempotent"] = (
        affiliates_rerun.created == 0
        and affiliates_rerun.skipped_existing ==
        affiliates.created + affiliates.skipped_existing)
    return res
