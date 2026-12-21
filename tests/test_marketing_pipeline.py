"""Phase 109 — marketing pipeline: Instagram → CRM → JEV → attribution → KPI-02."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.adapters.marketing import (  # noqa: E402
    InstagramLeadIntake, IntakeError)
from livery_core.crm_timeline import LeadTimeline  # noqa: E402
from livery_core.marketing_pipeline import (  # noqa: E402
    MarketingPipeline, PipelineError)

T0 = datetime(2027, 11, 23, 10, 0, tzinfo=timezone.utc)


def _payload(leadgen_id="lg-1", campaign="camp-9", ad="ad-7",
             name="Rui Costa", phone="+351912345678",
             message="Airport transfer tomorrow"):
    return {"entry": [{"changes": [{
        "field": "leadgen",
        "value": {"leadgen_id": leadgen_id, "platform": "ig",
                  "campaign_id": campaign, "ad_id": ad, "form_id": "f-3",
                  "field_data": [
                      {"name": "full_name", "values": [name]},
                      {"name": "phone_number", "values": [phone]},
                      {"name": "message", "values": [message]}]},
    }]}]}


def _pipeline(**kw):
    kw.setdefault("intake", InstagramLeadIntake(verifier=lambda b, s: True))
    kw.setdefault("timeline", LeadTimeline())
    return MarketingPipeline(**kw)


class TestIngest:
    def test_full_processing_chain(self):
        acks = []
        pipe = _pipeline(ack_sender=lambda phone, name: acks.append(phone)
                         or f"msg-{len(acks)}")
        out = pipe.ingest_webhook(_payload(), raw_body=b"x",
                                  signature="ok", at=T0)
        p = out[0]
        # CRM timeline: created + triage status change recorded
        kinds = [e.kind.value for e in pipe.timeline.history("lg-1")]
        assert kinds[:2] == ["created", "status_change"]
        created = pipe.timeline.history("lg-1")[0]
        assert "camp-9" in created.detail and created.actor == "instagram"
        # JEV triage — unwired client → conservative fallback, never auto
        assert p.triage.engine == "fallback-rules"
        assert p.triage.action in ("llm_assist", "human")
        # ack sent via injected transport
        assert p.ack == "sent:msg-1" and acks == ["+351912345678"]

    def test_unwired_ack_is_honest_manual_followup(self):
        pipe = _pipeline()
        p = pipe.ingest_webhook(_payload(), at=T0)[0]
        assert p.ack.startswith("manual_follow_up")

    def test_bad_signature_propagates_refusal(self):
        pipe = _pipeline()
        with pytest.raises(IntakeError):
            pipe.intake._verifier = lambda b, s: False
            pipe.ingest_webhook(_payload(), raw_body=b"x",
                                signature="bad", at=T0)

    def test_repeat_customer_flagged_not_merged(self):
        pipe = _pipeline(known_contacts={"351912345678": "cust-77"})
        p = pipe.ingest_webhook(_payload(), at=T0)[0]
        assert p.duplicate_of == "cust-77"
        notes = [e for e in pipe.timeline.history("lg-1")
                 if e.kind.value == "note"]
        assert notes and "not merged" in notes[0].detail

    def test_transport_keyword_routes_to_llm_assist(self):
        pipe = _pipeline()
        p = pipe.ingest_webhook(
            _payload(message="Need a ride to the airport"), at=T0)[0]
        assert p.triage.intent == "transport"
        assert p.triage.action == "llm_assist"   # fallback never auto-quotes


class TestConversion:
    def test_conversion_join_with_evidence(self):
        pipe = _pipeline()
        pipe.ingest_webhook(_payload(), at=T0)
        conv = pipe.convert("lg-1", booking_ref="BKG-100",
                            at=T0 + timedelta(hours=3), actor="ana")
        ev = conv.evidence
        assert ev["demand_origin"] == "platform_generated"
        assert ev["campaign_id"] == "camp-9" and "lg-1" in ev["chain"]
        assert pipe.timeline.current_status("lg-1") == "converted"

    def test_unknown_lead_refused(self):
        pipe = _pipeline()
        with pytest.raises(PipelineError):
            pipe.convert("ghost", booking_ref="B", at=T0, actor="a")


class TestKpi02:
    def test_report_by_campaign(self):
        pipe = _pipeline()
        pipe.ingest_webhook(_payload("lg-1"), at=T0)
        pipe.ingest_webhook(_payload("lg-2", campaign="camp-9",
                                     phone="+351900000001"), at=T0)
        pipe.ingest_webhook(_payload("lg-3", campaign="camp-10",
                                     phone="+351900000002"), at=T0)
        pipe.convert("lg-1", booking_ref="B1", at=T0, actor="a")
        rep = pipe.kpi02_report()
        assert rep["by_campaign"]["camp-9"] == {
            "leads": 2, "converted": 1, "conversion_pct": 50.0}
        assert rep["by_campaign"]["camp-10"]["converted"] == 0
        assert rep["total_leads"] == 3 and rep["total_converted"] == 1

    def test_uncampaigned_counted_separately(self):
        pipe = _pipeline()
        pipe.ingest_webhook(_payload("lg-9", campaign=""), at=T0)
        rep = pipe.kpi02_report()
        assert rep["without_campaign"]["leads"] == 1
        assert "camp-9" not in rep["by_campaign"]
