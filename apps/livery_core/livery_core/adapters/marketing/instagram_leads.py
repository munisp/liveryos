"""Instagram / Meta lead-ads intake (Phase 104) — DDPortugal BRD CHN-02.

Parses Meta leadgen webhook payloads into CRM leads with campaign
metadata. Signature verification is TRANSPORT-INJECTED: a verifier
callable (payload_bytes, signature) -> bool is required; without one
the adapter refuses loudly (no unverified marketing data into the CRM).
Duplicate leadgen ids are dropped as idempotent retries, not re-created.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional


class IntakeError(ValueError):
    pass


class NotWiredError(RuntimeError):
    pass


@dataclass(frozen=True)
class MarketingLead:
    leadgen_id: str
    source: str                    # "instagram" | "facebook"
    campaign_id: str
    ad_id: str
    form_id: str
    full_name: str
    phone: str
    message: str


class InstagramLeadIntake:
    def __init__(self, *,
                 verifier: Optional[Callable[[bytes, str], bool]] = None):
        self._verifier = verifier
        self._seen: set[str] = set()

    def ingest(self, payload: dict, *, raw_body: bytes = b"",
               signature: str = "") -> list[MarketingLead]:
        if self._verifier is None:
            raise NotWiredError(
                "no signature verifier wired — refusing unverified "
                "leadgen traffic (wire the Meta app-secret HMAC check)")
        if not self._verifier(raw_body, signature):
            raise IntakeError("webhook signature verification failed")
        out = []
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                if change.get("field") != "leadgen":
                    continue
                v = change.get("value", {})
                leadgen_id = str(v.get("leadgen_id", ""))
                if not leadgen_id:
                    raise IntakeError("leadgen change without id")
                if leadgen_id in self._seen:
                    continue              # idempotent retry
                fields = {f["name"]: str(f.get("values", [""])[0])
                          for f in v.get("field_data", [])}
                lead = MarketingLead(
                    leadgen_id=leadgen_id,
                    source="instagram" if v.get("platform") == "ig"
                    else "facebook",
                    campaign_id=str(v.get("campaign_id", "")),
                    ad_id=str(v.get("ad_id", "")),
                    form_id=str(v.get("form_id", "")),
                    full_name=fields.get("full_name", ""),
                    phone=fields.get("phone_number", ""),
                    message=fields.get("message", ""),
                )
                self._seen.add(leadgen_id)
                out.append(lead)
        return out
