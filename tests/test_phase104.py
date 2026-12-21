"""Phase 104 — chauffeur metrics (FLT-06), Instagram leads (CHN-02),
lead timeline (CRM-03)."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.chauffeur_metrics import (  # noqa: E402
    JobRecord, MetricsError, chauffeur_metrics)
from livery_core.adapters.marketing import (  # noqa: E402
    IntakeError, InstagramLeadIntake, MarketingLead, NotWiredError)
from livery_core.crm_timeline import LeadTimeline, TimelineError  # noqa: E402

T0 = datetime(2027, 9, 6, 10, 0, tzinfo=timezone.utc)
ALL_MS = frozenset({"accepted", "en_route", "at_pickup", "onboard",
                    "completed"})


def _job(ref, promised_h, arrival_delta_min, completed=True,
         milestones=ALL_MS, rating=None):
    return JobRecord(ref, T0 + timedelta(hours=promised_h),
                     T0 + timedelta(hours=promised_h,
                                    minutes=arrival_delta_min),
                     milestones, completed, rating)


class TestMetrics:
    def test_full_report(self):
        jobs = [
            _job("B1", 10, -2, rating=5),          # early → on time
            _job("B2", 12, 3, rating=4),           # within 5-min grace
            _job("B3", 14, 20, rating=2),          # late
            _job("B4", 16, 0, completed=False),    # excluded from pct
        ]
        m = chauffeur_metrics("drv-1", jobs)
        assert m["jobs_total"] == 4 and m["jobs_completed"] == 3
        assert str(m["punctuality_pct"]) == "66.7"
        assert str(m["status_compliance_pct"]) == "100.0"
        assert str(m["avg_rating"]) == "3.67"
        assert m["jobs_with_feedback"] == 3

    def test_no_arrival_data_is_null_not_fake(self):
        m = chauffeur_metrics("drv-2", [JobRecord(
            "B1", T0, None, ALL_MS, True, None)])
        assert m["punctuality_pct"] is None
        assert any("not computable" in c for c in m["caveats"])

    def test_partial_milestone_compliance(self):
        jobs = [_job("B1", 10, 0, milestones=frozenset(
            {"accepted", "completed"}))]
        m = chauffeur_metrics("drv-3", jobs)
        assert str(m["status_compliance_pct"]) == "40.0"

    def test_validation(self):
        with pytest.raises(MetricsError):
            chauffeur_metrics("d", [_job("B1", 10, 0, rating=9)])


PAYLOAD = {
    "entry": [{"changes": [{
        "field": "leadgen",
        "value": {"leadgen_id": "lg-1", "platform": "ig",
                  "campaign_id": "camp-9", "ad_id": "ad-7",
                  "form_id": "form-3",
                  "field_data": [
                      {"name": "full_name", "values": ["Rui Costa"]},
                      {"name": "phone_number", "values": ["+351912345678"]},
                      {"name": "message", "values": ["Airport transfer"]}]},
    }]}],
}


class TestInstagram:
    def test_unwired_refuses_loudly(self):
        with pytest.raises(NotWiredError):
            InstagramLeadIntake().ingest(PAYLOAD)

    def test_bad_signature_rejected(self):
        intake = InstagramLeadIntake(verifier=lambda b, s: False)
        with pytest.raises(IntakeError, match="signature"):
            intake.ingest(PAYLOAD, raw_body=b"x", signature="bad")

    def test_parses_lead_with_campaign_metadata(self):
        intake = InstagramLeadIntake(verifier=lambda b, s: True)
        leads = intake.ingest(PAYLOAD, raw_body=b"x", signature="ok")
        assert leads == [MarketingLead(
            leadgen_id="lg-1", source="instagram", campaign_id="camp-9",
            ad_id="ad-7", form_id="form-3", full_name="Rui Costa",
            phone="+351912345678", message="Airport transfer")]

    def test_duplicate_leadgen_id_is_idempotent(self):
        intake = InstagramLeadIntake(verifier=lambda b, s: True)
        first = intake.ingest(PAYLOAD, raw_body=b"x", signature="ok")
        second = intake.ingest(PAYLOAD, raw_body=b"x", signature="ok")
        assert len(first) == 1 and second == []


class TestTimeline:
    def test_history_status_and_report(self):
        tl = LeadTimeline()
        tl.record(lead_ref="L1", kind="created", at=T0, actor="system")
        tl.record(lead_ref="L1", kind="follow_up",
                  at=T0 + timedelta(hours=1), actor="ana",
                  detail="called customer")
        tl.record(lead_ref="L1", kind="status_change",
                  at=T0 + timedelta(hours=2), actor="ana",
                  detail="qualified")
        tl.record(lead_ref="L1", kind="converted",
                  at=T0 + timedelta(hours=3), actor="ana")
        tl.record(lead_ref="L2", kind="created",
                  at=T0 + timedelta(hours=4), actor="system")
        assert tl.current_status("L1") == "converted"
        assert tl.current_status("L2") == "new"
        hist = tl.history("L1")
        assert [e.kind.value for e in hist] == [
            "created", "follow_up", "status_change", "converted"]
        rep = tl.report()
        assert rep["leads"] == 2
        assert rep["by_status"] == {"converted": 1, "new": 1}

    def test_actor_required(self):
        tl = LeadTimeline()
        with pytest.raises(TimelineError, match="anonymous"):
            tl.record(lead_ref="L1", kind="note", at=T0, actor="")
