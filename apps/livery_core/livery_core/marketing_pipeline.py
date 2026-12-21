"""Marketing pipeline (Phase 109) — wires Instagram lead intake into the
CRM, outreach engine, attribution and KPI-02 reporting.

Flow per verified leadgen lead:

    InstagramLeadIntake (signature-verified)
      → dedupe check against known contacts (flag, never merge silently)
      → crm_timeline "created" (actor=instagram, campaign metadata kept)
      → JEV triage (engine-labeled; unwired Jev = conservative fallback,
        never auto-quote)
      → optional auto-acknowledgement via injected transport (unwired =
        honest "manual follow-up" note, not a fake send)
      → conversion join: convert() links lead → booking with the full
        campaign chain as §6 demand-origin evidence
      → kpi02_report(): leads → qualified → converted per campaign

All wiring rules from the rest of the platform apply: no unverified
webhooks, no silent duplicates, no fabricated sends.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional

from .adapters.marketing import InstagramLeadIntake, MarketingLead
from .adapters.jev.client import JevClient
from .adapters.jev.triage import TriageResult, triage_request
from .crm_timeline import LeadTimeline
from .dedupe import _norm_phone


class PipelineError(ValueError):
    pass


@dataclass(frozen=True)
class ProcessedLead:
    lead: MarketingLead
    triage: TriageResult
    duplicate_of: str            # phone tail of matched contact, "" if new
    ack: str                     # "sent:<message_id>" | "manual_follow_up:<reason>"
    status: str = "new"


@dataclass
class Conversion:
    leadgen_id: str
    booking_ref: str
    evidence: dict


class MarketingPipeline:
    def __init__(self, *, intake: InstagramLeadIntake,
                 timeline: LeadTimeline,
                 jev_client: Optional[JevClient] = None,
                 ack_sender: Optional[Callable[[str, str], str]] = None,
                 known_contacts: Optional[dict[str, str]] = None) -> None:
        self.intake = intake
        self.timeline = timeline
        self.jev_client = jev_client
        self.ack_sender = ack_sender
        # known_contacts: normalized phone tail → contact ref (customers,
        # existing leads). Repeat contacts are flagged, not duplicated.
        self.known_contacts = dict(known_contacts or {})
        self.leads: dict[str, ProcessedLead] = {}
        self.conversions: list[Conversion] = []

    # ------------------------------------------------------------ ingest
    def ingest_webhook(self, payload: dict, *, raw_body: bytes = b"",
                       signature: str = "",
                       at: datetime) -> list[ProcessedLead]:
        out = []
        for lead in self.intake.ingest(payload, raw_body=raw_body,
                                       signature=signature):
            out.append(self._process(lead, at))
        return out

    def _process(self, lead: MarketingLead, at: datetime) -> ProcessedLead:
        phone_tail = _norm_phone(lead.phone)[-9:]
        duplicate_of = ""
        if phone_tail:
            for known_phone, ref in self.known_contacts.items():
                if known_phone.endswith(phone_tail):
                    duplicate_of = ref
                    break
        self.timeline.record(
            lead_ref=lead.leadgen_id, kind="created", at=at,
            actor="instagram",
            detail=f"campaign={lead.campaign_id} ad={lead.ad_id} "
                   f"form={lead.form_id}"
                   + (f" duplicate_of={duplicate_of}" if duplicate_of
                      else ""))
        triage = triage_request(
            lead.message or lead.full_name or "no message",
            client=self.jev_client)
        self.timeline.record(
            lead_ref=lead.leadgen_id, kind="status_change", at=at,
            actor="jev-triage",
            detail=f"route={triage.action} intent={triage.intent} "
                   f"engine={triage.engine}")
        if duplicate_of:
            self.timeline.record(
                lead_ref=lead.leadgen_id, kind="note", at=at,
                actor="pipeline",
                detail=f"likely existing contact {duplicate_of} — "
                       "flagged for review, not merged")
        if self.ack_sender is not None:
            message_id = self.ack_sender(lead.phone, lead.full_name)
            ack = f"sent:{message_id}"
        else:
            ack = ("manual_follow_up:no ack transport wired — "
                   "lead awaits human contact")
        processed = ProcessedLead(lead=lead, triage=triage,
                                  duplicate_of=duplicate_of, ack=ack)
        self.leads[lead.leadgen_id] = processed
        return processed

    # --------------------------------------------------------- conversion
    def convert(self, leadgen_id: str, *, booking_ref: str,
                at: datetime, actor: str) -> Conversion:
        if leadgen_id not in self.leads:
            raise PipelineError(f"unknown lead {leadgen_id!r}")
        lead = self.leads[leadgen_id].lead
        self.timeline.record(lead_ref=leadgen_id, kind="converted",
                             at=at, actor=actor,
                             detail=f"booking={booking_ref}")
        self.leads[leadgen_id] = ProcessedLead(
            **{**self.leads[leadgen_id].__dict__, "status": "converted"})
        evidence = {
            "demand_origin": "platform_generated",
            "source": lead.source,
            "leadgen_id": leadgen_id,
            "campaign_id": lead.campaign_id,
            "ad_id": lead.ad_id,
            "chain": f"{lead.source} campaign {lead.campaign_id} → lead "
                     f"{leadgen_id} → booking {booking_ref}",
        }
        conv = Conversion(leadgen_id, booking_ref, evidence)
        self.conversions.append(conv)
        return conv

    # -------------------------------------------------------------- KPI-02
    def kpi02_report(self) -> dict:
        """Conversion by channel/campaign: leads → converted, with the
        campaign chain visible. Leads without campaign metadata are
        counted separately — never silently attributed."""
        campaigns: dict[str, dict] = {}
        uncampaigned = {"leads": 0, "converted": 0}
        for p in self.leads.values():
            key = p.lead.campaign_id or ""
            bucket = campaigns.setdefault(
                key, {"leads": 0, "converted": 0}) if key else uncampaigned
            bucket["leads"] += 1
            if p.status == "converted":
                bucket["converted"] += 1
        for key, b in campaigns.items():
            b["conversion_pct"] = round(
                100 * b["converted"] / b["leads"], 1) if b["leads"] else 0.0
        return {"by_campaign": campaigns,
                "without_campaign": uncampaigned,
                "total_leads": len(self.leads),
                "total_converted": len(self.conversions)}
