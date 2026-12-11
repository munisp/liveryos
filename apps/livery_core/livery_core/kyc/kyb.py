"""KYB — company registry validation, beneficial owners, sanctions screening.

Business verification beyond documents: the company must exist in the
official registry, its beneficial owners must be declared, and neither the
company nor its owners may appear on sanctions lists.

- Registry number validation is IN CODE (checksum algorithms are
  deterministic — PT NIPC 9-digit mod-11 checksum), never delegated to a
  model.
- Registry lookups and sanctions lists are injectable sources; a missing
  source fails CLOSED (review), never open.
- Provenance labels every screening result.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional


class KybError(RuntimeError):
    pass


def validate_pt_nipc(nipc: str) -> bool:
    """Portuguese NIPC/NIF: 9 digits, mod-11 checksum (first digit of valid
    ranges). Deterministic — belongs in code, not in a model."""
    digits = "".join(c for c in nipc if c.isdigit())
    if len(digits) != 9 or digits[0] not in "1256789":
        return False
    total = sum(int(digits[i]) * (9 - i) for i in range(8))
    check = 11 - (total % 11)
    check = 0 if check >= 10 else check
    return check == int(digits[8])


@dataclass(frozen=True)
class BeneficialOwner:
    name: str
    share_pct: float
    id_ref: str                        # pseudonymized reference, not PII blob

    def __post_init__(self):
        if not (0.0 < self.share_pct <= 100.0):
            raise KybError(f"share_pct {self.share_pct} out of range")
        if not self.name or not self.id_ref:
            raise KybError("beneficial owner name and id_ref required")


@dataclass(frozen=True)
class CompanyRecord:
    registry_number: str
    legal_name: str
    market: str
    active: bool
    owners: tuple


@dataclass(frozen=True)
class ScreeningResult:
    verdict: str                       # "pass" | "fail" | "review"
    registry_match: Optional[float]
    sanctions_hit: Optional[bool]      # None = list source unavailable
    engine: str                        # provenance
    detail: str = ""


RegistryLookup = Callable[[str, str], Optional[CompanyRecord]]  # (number, market)
SanctionsLookup = Callable[[str], bool]    # name/ref -> hit?


class KybScreener:
    """Registry + sanctions screening with fail-closed semantics."""

    def __init__(self, *, registry: Optional[RegistryLookup] = None,
                 sanctions: Optional[SanctionsLookup] = None,
                 min_name_match: float = 0.90):
        self._registry = registry
        self._sanctions = sanctions
        self._min_name_match = min_name_match

    def screen(self, *, registry_number: str, legal_name: str,
               market: str, owners: tuple) -> ScreeningResult:
        if market == "PT" and not validate_pt_nipc(registry_number):
            return ScreeningResult("fail", 0.0, None, "registry",
                                   "registry number fails checksum")
        if not owners:
            return ScreeningResult("review", None, None, "registry",
                                   "no beneficial owners declared")
        if sum(o.share_pct for o in owners) > 100.0 + 1e-6:
            return ScreeningResult("fail", None, None, "registry",
                                   "ownership shares exceed 100%")

        if self._registry is None:
            return ScreeningResult("review", None, None, "manual_review",
                                   "no registry source configured — fail "
                                   "closed to human verification")
        rec = self._registry(registry_number, market)
        if rec is None:
            return ScreeningResult("fail", 0.0, None, "registry",
                                   "company not found in registry")
        if not rec.active:
            return ScreeningResult("fail", None, None, "registry",
                                   "company is not active in registry")
        match = _name_similarity(legal_name, rec.legal_name)
        if match < self._min_name_match:
            return ScreeningResult("fail", round(match, 4), None, "registry",
                                   f"legal name mismatch ({match:.2f})")

        if self._sanctions is None:
            return ScreeningResult("review", round(match, 4), None,
                                   "manual_review",
                                   "no sanctions source configured — fail "
                                   "closed")
        hits = [o.name for o in owners if self._sanctions(o.id_ref)]
        if self._sanctions(rec.registry_number):
            hits.append(rec.legal_name)
        if hits:
            return ScreeningResult("fail", round(match, 4), True,
                                   "sanctions",
                                   f"sanctions hit: {len(hits)} party(ies)")
        return ScreeningResult("pass", round(match, 4), False,
                               "registry+sanctions", "registry and sanctions "
                               "screening clear")


def _name_similarity(a: str, b: str) -> float:
    """Deterministic token-overlap similarity. Not a fuzzy ML match — just a
    transparent, explainable ratio an auditor can recompute by hand."""
    ta = set("".join(c.lower() if c.isalnum() else " " for c in a).split())
    tb = set("".join(c.lower() if c.isalnum() else " " for c in b).split())
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)
