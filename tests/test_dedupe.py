"""Phase 96 — duplicate detection (DDPortugal BRD CHN-04)."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "livery_core"))

from livery_core.dedupe import (  # noqa: E402
    DedupeError, Enquiry, MergeRegister, find_duplicates)

T0 = datetime(2027, 7, 1, 10, 0, tzinfo=timezone.utc)


def _enq(ref, name, phone, hours=0, service="airport transfer", email=""):
    return Enquiry(ref=ref, customer_name=name, phone=phone,
                   pickup_at=T0 + timedelta(hours=hours), service=service,
                   email=email)


EXISTING = [
    _enq("E1", "Rui Costa", "+351912345678", hours=1),
    _enq("E2", "Maria Santos", "+351967001122", hours=26),
    _enq("E3", "Ana Pereira", "+35121111222", hours=1, service="hourly disposal"),
]


class TestFind:
    def test_strong_match_same_person(self):
        new = _enq("E9", "Rui  Costa", "912345678", hours=2)
        matches = find_duplicates(new, EXISTING)
        assert [m.ref for m in matches] == ["E1"]
        assert matches[0].score >= 0.8
        assert "phone" in matches[0].shared and "time_window" in matches[0].shared

    def test_no_match_when_nothing_shared(self):
        new = _enq("E9", "John Smith", "+44207123456", hours=200)
        assert find_duplicates(new, EXISTING) == []

    def test_time_window_boundary(self):
        new = _enq("E9", "Different Name", "+351912345678", hours=3.1)
        m_default = find_duplicates(new, EXISTING, window_minutes=120)
        m_wide = find_duplicates(new, EXISTING, window_minutes=200)
        # E1: phone+service match but 2.1h away → outside default window
        assert "time_window" not in (m_default[0].shared if m_default else ())
        assert "time_window" in m_wide[0].shared

    def test_never_matches_itself(self):
        assert find_duplicates(EXISTING[0], EXISTING) == [] or \
            all(m.ref != "E1" for m in find_duplicates(EXISTING[0], EXISTING))

    def test_email_counts_as_contact(self):
        new = _enq("E9", "R Costa", "", hours=1,
                   email="rui@example.com")
        e = _enq("E7", "R Costa", "", hours=1, email="rui@example.com")
        m = find_duplicates(new, [e])
        assert m and "email" in m[0].shared

    def test_threshold_and_weights_validated(self):
        new = _enq("E9", "Rui Costa", "+351912345678", hours=1)
        with pytest.raises(DedupeError):
            find_duplicates(new, EXISTING, threshold=0)
        with pytest.raises(DedupeError):
            find_duplicates(new, EXISTING,
                            weights={"name": 0.5, "phone": 0.2,
                                     "time": 0.1, "service": 0.1})

    def test_deterministic_ordering(self):
        new = _enq("E9", "Rui Costa", "+351912345678", hours=1)
        a = find_duplicates(new, EXISTING)
        b = find_duplicates(new, list(reversed(EXISTING)))
        assert [(m.ref, m.score) for m in a] == [(m.ref, m.score) for m in b]


class TestMergeRegister:
    def test_decisions_audited(self):
        r = MergeRegister()
        r.decide(keep_ref="E1", drop_ref="E9", action="merge",
                 actor="dispatcher", reason="same caller confirmed", at=T0)
        assert r.merged_away("E9") and not r.merged_away("E1")
        d = r.decisions[0]
        assert d.actor and d.reason and d.at

    def test_no_self_merge_and_reason_required(self):
        r = MergeRegister()
        with pytest.raises(DedupeError):
            r.decide(keep_ref="E1", drop_ref="E1", action="merge",
                     actor="x", reason="y", at=T0)
        with pytest.raises(DedupeError):
            r.decide(keep_ref="E1", drop_ref="E2", action="merge",
                     actor="x", reason="", at=T0)
        with pytest.raises(DedupeError):
            r.decide(keep_ref="E1", drop_ref="E2", action="vibes",
                     actor="x", reason="y", at=T0)
