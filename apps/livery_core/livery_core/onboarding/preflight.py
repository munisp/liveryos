"""Onboarding preflight — go_live is gated on verified integrations.

Each integration (payment rails, auth, BI, telephony, decision layer) has an
injectable checker. A REQUIRED check failing blocks go-live; an optional one
degrades with a labeled warning. A preflight that cannot run a checker does
NOT assume the integration works — it fails closed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

# service -> required for go-live?
REQUIRED_SERVICES = {
    "postgres": True,
    "keycloak": True,
    "payment_rails": True,
    "telephony": False,        # can launch without masked numbers (degraded)
    "metabase": False,         # BI optional at go-live
    "jev": False,              # decision layer has labeled fallback rules
}

Checker = Callable[[str, str], "CheckResult"]   # (tenant, market) -> result


@dataclass(frozen=True)
class CheckResult:
    service: str
    ok: bool
    detail: str


@dataclass(frozen=True)
class PreflightReport:
    tenant: str
    go_live_allowed: bool
    results: tuple
    blocking: tuple                 # required services that failed
    degraded: tuple                 # optional services that failed


def run_preflight(*, tenant: str, market: str,
                  checkers: dict) -> PreflightReport:
    """Run all service checks. A service with NO checker fails closed —
    unverified is not the same as working."""
    if not tenant:
        raise ValueError("tenant required")
    if market not in ("PT", "NG"):
        raise ValueError(f"market must be PT or NG, got {market!r}")
    results, blocking, degraded = [], [], []
    for service, required in REQUIRED_SERVICES.items():
        checker = checkers.get(service)
        if checker is None:
            res = CheckResult(service, False, "no checker wired — "
                              "unverified is not working")
        else:
            try:
                res = checker(tenant, market)
            except Exception as e:             # noqa: BLE001 — fail closed
                res = CheckResult(service, False, f"checker error: {e}")
        results.append(res)
        if not res.ok:
            (blocking if required else degraded).append(service)
    return PreflightReport(
        tenant=tenant, go_live_allowed=(len(blocking) == 0),
        results=tuple(results), blocking=tuple(sorted(blocking)),
        degraded=tuple(sorted(degraded)))
