"""Review queue tests — permission gating, tenant isolation, write-once
labels, audit accountability."""
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.adapters.jev.decision_log import InMemoryDecisionLog  # noqa: E402
from livery_core.adapters.jev.triage import TriageResult  # noqa: E402
from livery_core.onboarding.stakeholders import StakeholderRegistry  # noqa: E402
from livery_core.review import (  # noqa: E402
    ReviewError, ReviewPermissionError, ReviewQueue,
)

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def seeded(tenant="acme"):
    store = InMemoryDecisionLog()
    from livery_core.adapters.jev.decision_log import (INSERT_SQL,
                                                       insert_params)
    for intent in ("transport", "dining", "unclear"):
        res = TriageResult(intent=intent, complexity=2,
                           action="llm_assist", reason="seed",
                           engine="jev")
        store.execute(INSERT_SQL, insert_params(tenant, res, NOW))
    return store


def registry_with(role="owner", tenant="acme"):
    reg = StakeholderRegistry(tenant=tenant)
    reg.invite(email="rev@acme.example", role=role)
    reg.activate("rev@acme.example")
    return reg


def test_pending_requires_active_stakeholder():
    q = ReviewQueue(store=seeded(), registry=registry_with())
    assert len(q.pending("acme", "rev@acme.example")) == 3
    with pytest.raises(ReviewPermissionError, match="not a stakeholder"):
        q.pending("acme", "ghost@acme.example")


def test_pending_denies_suspended_and_unpermitted_roles():
    reg = registry_with()
    reg.suspend("rev@acme.example", reason="off")
    q = ReviewQueue(store=seeded(), registry=reg)
    with pytest.raises(ReviewPermissionError, match="ACTIVE"):
        q.pending("acme", "rev@acme.example")
    reg2 = registry_with(role="finance")      # finance lacks reviews.label
    q2 = ReviewQueue(store=seeded(), registry=reg2)
    with pytest.raises(ReviewPermissionError, match="reviews.label"):
        q2.pending("acme", "rev@acme.example")


def test_dispatcher_may_review():
    q = ReviewQueue(store=seeded(), registry=registry_with("dispatcher"))
    assert len(q.pending("acme", "rev@acme.example")) == 3


def test_label_happy_path_with_audit():
    q = ReviewQueue(store=seeded(), registry=registry_with())
    item = q.pending("acme", "rev@acme.example")[0]
    assert q.label("acme", item.row_id, reviewer="rev@acme.example",
                   intent_label="transport", outcome_ok=True,
                   reason="customer wanted airport run") == "labeled"
    assert len(q.pending("acme", "rev@acme.example")) == 2
    a = q.audit[-1]
    assert a.reviewer == "rev@acme.example" and a.reason
    assert a.intent_label == "transport" and a.outcome_ok is True


def test_label_requires_reason():
    q = ReviewQueue(store=seeded(), registry=registry_with())
    item = q.pending("acme", "rev@acme.example")[0]
    with pytest.raises(ReviewError, match="reason required"):
        q.label("acme", item.row_id, reviewer="rev@acme.example",
                intent_label="transport", outcome_ok=True, reason="  ")


def test_label_rejects_free_text_intent():
    q = ReviewQueue(store=seeded(), registry=registry_with())
    item = q.pending("acme", "rev@acme.example")[0]
    with pytest.raises(ReviewError, match="taxonomy"):
        q.label("acme", item.row_id, reviewer="rev@acme.example",
                intent_label="something custom", outcome_ok=True,
                reason="making up labels")


def test_label_write_once_conflict_surfaced():
    q = ReviewQueue(store=seeded(), registry=registry_with())
    item = q.pending("acme", "rev@acme.example")[0]
    q.label("acme", item.row_id, reviewer="rev@acme.example",
            intent_label="transport", outcome_ok=True, reason="ok")
    # Direct store relabel attempt (bypassing pending check) still fails
    with pytest.raises(Exception, match="write-once"):
        q._store.label(item.row_id, "dining", False)
    s = q.stats("acme", "rev@acme.example")
    assert s.pending == 2 and s.labeled == 1


def test_cross_tenant_labeling_refused():
    store = seeded("acme")
    reg = registry_with(tenant="acme")
    q = ReviewQueue(store=store, registry=reg)
    from livery_core.adapters.jev.decision_log import (INSERT_SQL,
                                                       insert_params)
    res = TriageResult(intent="hotel", complexity=1,
                       action="llm_assist", reason="seed", engine="jev")
    store.execute(INSERT_SQL, insert_params("other-tenant", res, NOW))
    other_row = store.pending("other-tenant")[0]
    with pytest.raises(ReviewError, match="cross-tenant"):
        q.label("acme", other_row.id, reviewer="rev@acme.example",
                intent_label="hotel", outcome_ok=True, reason="nosy")
    with pytest.raises(ReviewPermissionError, match="cross-tenant"):
        q.pending("other-tenant", "rev@acme.example")


def test_anonymous_reviewer_refused():
    q = ReviewQueue(store=seeded(), registry=registry_with())
    with pytest.raises(ReviewPermissionError, match="identity required"):
        q.pending("acme", "")


def test_stats_counts():
    q = ReviewQueue(store=seeded(), registry=registry_with())
    item = q.pending("acme", "rev@acme.example")[0]
    q.label("acme", item.row_id, reviewer="rev@acme.example",
            intent_label="dining", outcome_ok=False, reason="was dinner")
    s = q.stats("acme", "rev@acme.example")
    assert s.pending == 2 and s.labeled == 1
