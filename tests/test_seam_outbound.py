"""Phase BF reverse seam: LO -> CE action events.

incident.reported     every lost & found case crosses to CE (opens a
                      triaged case there) via the outbox — honest
                      degrade if the outbox is unwired.
partnerlead.submitted supply-fleet applications cross to CE's partner
                      vetting queue (kind=partner).

Pinned: deterministic event ids (at-least-once delivery + CE dedupe =
exactly-once effect), topics in the CE subscription allowlist, PII
fence (no passenger identity, no driver rosters cross).
"""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

import fake_frappe  # noqa: E402
from livery_core.adapters.events import (  # noqa: E402
    EVENT_TYPES, incident_reported, partnerlead_submitted)
from livery_core.api import lost_found_api, partner_lead_api  # noqa: E402
from livery_core.bridge.concierge_bridge import CE_EVENT_TOPICS  # noqa: E402

NOW = datetime(2026, 12, 12, 10, 0, 0, tzinfo=timezone.utc)


def _outbox_rows(fr):
    return fr.get_all("Livery Event Outbox", filters={})


# --- event factories --------------------------------------------------------

def test_topics_in_ce_subscription_and_catalog():
    assert "incident.reported" in CE_EVENT_TOPICS
    assert "partnerlead.submitted" in CE_EVENT_TOPICS
    assert "incident.reported" in EVENT_TYPES
    assert "partnerlead.submitted" in EVENT_TYPES


def test_incident_event_id_deterministic_per_case():
    a = incident_reported("lisboa_prime", case_id="lf_1", ride="r1",
                          reporter="driver", status="LOST",
                          description="wallet", occurred_at=NOW)
    b = incident_reported("lisboa_prime", case_id="lf_1", ride="r1",
                          reporter="driver", status="LOST",
                          description="wallet", occurred_at=NOW)
    c = incident_reported("lisboa_prime", case_id="lf_2", ride="r1",
                          reporter="driver", status="LOST",
                          description="wallet", occurred_at=NOW)
    assert a.event_id == b.event_id      # redelivery dedupes
    assert a.event_id != c.event_id      # distinct cases never collide


def test_partnerlead_event_id_deterministic_per_application():
    a = partnerlead_submitted("lagos_vip", application_id="pfa_1",
                              fleet_name="F", contact_name="C",
                              phone="+234", occurred_at=NOW)
    b = partnerlead_submitted("lagos_vip", application_id="pfa_1",
                              fleet_name="F", contact_name="C",
                              phone="+234", occurred_at=NOW)
    assert a.event_id == b.event_id


def test_incident_payload_carries_no_passenger_identity():
    """PII fence: the payload is refs + description only — no name,
    phone or email fields exist to leak."""
    ev = incident_reported("lisboa_prime", case_id="lf_1", ride="r1",
                           reporter="passenger", status="FOUND",
                           description="phone", booking_id="bk_1",
                           occurred_at=NOW)
    assert set(ev.payload) == {"case_id", "ride", "booking_id",
                               "reporter", "status", "description"}


# --- lost & found -> outbox ---------------------------------------------------

def test_report_case_emits_incident_reported():
    fr = fake_frappe.make_frappe()
    res = lost_found_api.report_case(
        "lisboa_prime", "ride-9", "driver", "LOST",
        "black leather wallet in rear seat", fr=fr)
    assert res["created"] is True
    rows = _outbox_rows(fr)
    assert len(rows) == 1
    row = rows[0]
    assert row.type == "incident.reported"
    payload = json.loads(row.payload)
    assert payload["case_id"] == res["case_id"]
    assert payload["description"] == "black leather wallet in rear seat"
    assert payload["reporter"] == "driver"
    # deterministic: event id derives from the case id
    assert row.event_id == row.name


def test_report_case_doubletap_emits_nothing_twice():
    fr = fake_frappe.make_frappe()
    lost_found_api.report_case(
        "lisboa_prime", "ride-9", "driver", "LOST", "wallet", fr=fr)
    res2 = lost_found_api.report_case(
        "lisboa_prime", "ride-9", "driver", "LOST", "wallet", fr=fr)
    assert res2["created"] is False
    assert len(_outbox_rows(fr)) == 1   # the double-tap is not two CE cases


def test_report_case_outbox_failure_degrades_not_blocks(monkeypatch):
    fr = fake_frappe.make_frappe()

    def boom(event, *, fr=None):
        raise RuntimeError("outbox table missing")

    monkeypatch.setattr(
        "livery_core.adapters.frappe_outbox.emit", boom)
    res = lost_found_api.report_case(
        "lisboa_prime", "ride-9", "driver", "LOST", "wallet", fr=fr)
    assert res["created"] is True        # operations never blocked by the seam


# --- partner lead intake --------------------------------------------------------

def test_submit_partner_lead_emits_event():
    fr = fake_frappe.make_frappe()
    res = partner_lead_api.submit(
        "lagos_vip", "Lagos Executive Rides", "Adaeze Okafor",
        phone="+2348012345678", market="ng", fleet_size=12,
        notes="airport corridor focus", fr=fr)
    assert res["submitted"] is True
    assert res["application_id"].startswith("pfa_")
    rows = _outbox_rows(fr)
    assert len(rows) == 1
    row = rows[0]
    assert row.type == "partnerlead.submitted"
    payload = json.loads(row.payload)
    assert payload["fleet_name"] == "Lagos Executive Rides"
    assert payload["market"] == "NG"     # normalized
    assert payload["fleet_size"] == 12
    assert payload["application_id"] == res["application_id"]


def test_submit_partner_lead_resubmission_is_deterministic():
    fr = fake_frappe.make_frappe()
    r1 = partner_lead_api.submit("lagos_vip", "Fleet A", "Contact A",
                                 email="a@fleet.ng", market="NG", fr=fr)
    # same fleet + same contact -> same application id (CE absorbs it)
    rid2 = partner_lead_api.application_id_for("lagos_vip", "fleet a ",
                                               " A@FLEET.NG")
    assert r1["application_id"] == rid2


def test_submit_partner_lead_requires_contact():
    fr = fake_frappe.make_frappe()
    with pytest.raises(partner_lead_api.PartnerLeadError):
        partner_lead_api.submit("lagos_vip", "Fleet A", "Contact A",
                                market="NG", fr=fr)


def test_submit_partner_lead_refuses_unknown_market():
    """Currency fence: a fleet operates in exactly one of the two
    markets — a third market would have no currency to bill in."""
    fr = fake_frappe.make_frappe()
    with pytest.raises(partner_lead_api.PartnerLeadError):
        partner_lead_api.submit("lisboa_prime", "Fleet A", "Contact A",
                                phone="+351", market="GH", fr=fr)
    with pytest.raises(partner_lead_api.PartnerLeadError):
        partner_lead_api.submit("lisboa_prime", "", "Contact A",
                                phone="+351", market="PT", fr=fr)
