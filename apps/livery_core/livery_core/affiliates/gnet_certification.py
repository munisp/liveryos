"""GNet / GRES conformance self-certification harness.

Honest scope: this certifies OUR mapping layer against the properties
network conformance actually tests — lossless round-trips, bidirectional
status mapping with no collisions, money preserved in integer minor
units, unicode survival, and boundary rejection of unknown statuses.

It is NOT LimoAnywhere/GNet endorsement: the draft wire names in
gres.py only become final when the GNet sandbox delivers its schema
(docs/phase0/gnet-application-prep.md budgets 4–8 weeks). When it does,
_this harness stays_ — swap the sandbox's sample payloads into
SCENARIOS and the same battery becomes the live conformance run.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from .gres import (FROM_GRES_STATUS, TO_GRES_STATUS, GresBooking,
                   GresMappingError, from_gres_payload, from_gres_status,
                   roundtrip_check, to_gres_payload, to_gres_status)

TS = datetime(2027, 3, 15, 9, 30, tzinfo=timezone.utc)


@dataclass(frozen=True)
class ScenarioResult:
    name: str
    passed: bool
    detail: str


def _booking(**over) -> GresBooking:
    base = dict(
        reservation_id="RES-9001", status="BOOKED",
        passenger_name="Adaeze Okafor", pickup_at=TS,
        pickup_address="Murtala Muhammed Intl, Lagos",
        dropoff_address="Eko Hotel, Victoria Island",
        vehicle_class="sedan", rate_minor=4500000, currency="NGN",
        originator_system="LIVERYOS-NG", affiliate_system="GNET-PARTNER-7",
    )
    base.update(over)
    return GresBooking(**base)


def _expect_error(fn, exc, label: str) -> str:
    try:
        fn()
    except exc:
        return f"rejected as required ({label})"
    raise AssertionError(f"expected {exc.__name__} for {label}")


def _run(name: str, fn) -> ScenarioResult:
    try:
        detail = fn()
        return ScenarioResult(name=name, passed=True, detail=detail)
    except Exception as e:  # noqa: BLE001 — a failed scenario is data
        return ScenarioResult(name=name, passed=False, detail=str(e))


def _scenarios() -> list[tuple[str, object]]:
    def farm_out_offer():
        assert roundtrip_check(_booking()), "round-trip not lossless"
        return "canonical → wire → canonical identity holds"

    def unicode_and_minor_units():
        b = _booking(passenger_name="José São Tomé — 中 Lagos",
                     rate_minor=123456789)
        back = from_gres_payload(to_gres_payload(b))
        assert back == b
        assert back.rate_minor == 123456789 and isinstance(back.rate_minor, int)
        return "unicode passenger + 9-digit minor units survive verbatim"

    def none_rate():
        b = _booking(rate_minor=None)
        assert roundtrip_check(b)
        return "unpriced reservation (rate=None) round-trips"

    def status_coverage():
        for liv, gres in TO_GRES_STATUS.items():
            assert to_gres_status(liv) == gres
        for gres, liv in FROM_GRES_STATUS.items():
            assert from_gres_status(gres) == liv
        return (f"{len(TO_GRES_STATUS)} livery→GRES, "
                f"{len(FROM_GRES_STATUS)} GRES→livery, no collisions on entry")

    def status_no_unknowns():
        _expect_error(lambda: to_gres_status("TELEPORTED"),
                      GresMappingError, "unknown livery status")
        _expect_error(lambda: from_gres_status("MAYBE_DONE"),
                      GresMappingError, "unknown GRES code")
        return "unknown statuses refused at the boundary, never guessed"

    def missing_required_field():
        p = to_gres_payload(_booking())
        p.pop("passengerName")
        _expect_error(lambda: from_gres_payload(p),
                      GresMappingError, "missing passengerName")
        return "missing required wire field rejected"

    def bad_datetime():
        p = to_gres_payload(_booking())
        p["pickupDateTime"] = "next Tuesday"
        _expect_error(lambda: from_gres_payload(p),
                      GresMappingError, "garbage pickupDateTime")
        return "unparseable datetime rejected"

    def status_validated_on_ingress():
        p = to_gres_payload(_booking(status="DONE"))
        p["status"] = "WARP_DRIVE"
        _expect_error(lambda: from_gres_payload(p),
                      GresMappingError, "invalid status on ingress")
        return "ingress payload with unknown status refused"

    def full_lifecycle():
        path = ["BOOKED", "DISPATCHED", "ENROUTE", "ARRIVED", "ONBOARD", "DONE"]
        for code in path:
            b = _booking(status=code)
            assert roundtrip_check(b), f"round-trip broke at {code}"
        return " → ".join(path) + " all lossless"

    def cancellation_paths():
        for code in ("CANCELLED", "NOSHOW"):
            b = _booking(status=code)
            assert roundtrip_check(b)
        return "CANCELLED + NOSHOW round-trip"

    return [
        ("farm-out offer round-trip", farm_out_offer),
        ("unicode + minor units", unicode_and_minor_units),
        ("unpriced reservation", none_rate),
        ("status map coverage", status_coverage),
        ("unknown statuses refused", status_no_unknowns),
        ("missing required field refused", missing_required_field),
        ("bad datetime refused", bad_datetime),
        ("ingress status validation", status_validated_on_ingress),
        ("full trip lifecycle", full_lifecycle),
        ("cancellation paths", cancellation_paths),
    ]


DISCLAIMER = (
    "Self-certification of the LiveryOS GRES mapping layer against "
    "round-trip and boundary properties. NOT endorsed by, affiliated "
    "with, or validated against LimoAnywhere/GNet infrastructure — "
    "sandbox conformance pending (docs/phase0/gnet-application-prep.md)."
)


def certify() -> dict:
    results = [_run(name, fn) for name, fn in _scenarios()]
    failed = [r for r in results if not r.passed]
    return {
        "certified": not failed,
        "total": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "scenarios": [r.__dict__ for r in results],
        "disclaimer": DISCLAIMER,
    }
