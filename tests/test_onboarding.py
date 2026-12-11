"""Onboarding tests — workflow resume/compensation, stakeholder lifecycle,
API key issuance/rotation, preflight gating."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.onboarding import (  # noqa: E402
    NotWiredError, OnboardingError, OnboardingWorkflow, StepExecutor,
    StakeholderError, StakeholderRegistry,
    ApiKeyError, InMemoryApiKeyStore, issue_key, sdk_config,
    CheckResult, run_preflight,
)

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


# ---------------- workflow ----------------

def exec_all(calls):
    return {s: StepExecutor(do=lambda ctx, s=s: calls.append(s))
            for s in ("registry", "site_provision", "market_defaults",
                      "admin_user", "keycloak_realm", "payment_rails",
                      "telephony_pool", "widget_keys", "kyc_profile",
                      "go_live")}


def test_workflow_happy_path_runs_all_steps_in_order():
    calls = []
    wf = OnboardingWorkflow(tenant="acme", market="PT", executors=exec_all(calls))
    assert wf.run() == "live"
    assert calls[0] == "registry" and calls[-1] == "go_live"
    assert len(calls) == 10


def test_workflow_requires_market():
    with pytest.raises(OnboardingError, match="PT or NG"):
        OnboardingWorkflow(tenant="acme", market="XX")


def test_workflow_fails_closed_without_executor():
    wf = OnboardingWorkflow(tenant="acme", market="PT",
                            executors={"registry": StepExecutor(do=lambda c: None)})
    with pytest.raises(NotWiredError, match="no executor"):
        wf.run()
    assert wf.steps["registry"].status == "done"
    assert wf.steps["site_provision"].status == "failed"


def test_workflow_resume_skips_completed_steps():
    calls = []
    executors = exec_all(calls)
    def boom(ctx):
        raise RuntimeError("kc down")
    executors["keycloak_realm"] = StepExecutor(do=boom)
    wf = OnboardingWorkflow(tenant="acme", market="PT", executors=executors)
    with pytest.raises(OnboardingError, match="resumable"):
        wf.run()
    done_before = list(calls)
    assert "go_live" not in done_before
    executors["keycloak_realm"] = StepExecutor(
        do=lambda ctx: calls.append("keycloak_realm"))
    wf._executors = executors
    assert wf.resume() == "live"
    # completed steps were NOT re-run
    assert calls.count("registry") == 1
    assert "go_live" in calls


def test_workflow_compensation_reverse_order_and_surfaced_errors():
    calls = []
    comp = []
    executors = exec_all(calls)
    executors["registry"] = StepExecutor(
        do=lambda c: calls.append("registry"),
        compensate=lambda c: comp.append("unregister"))
    executors["site_provision"] = StepExecutor(
        do=lambda c: calls.append("site_provision"),
        compensate=lambda c: (_ for _ in ()).throw(RuntimeError("rm failed")))
    executors["go_live"] = StepExecutor(
        do=lambda c: (_ for _ in ()).throw(RuntimeError("dns down")))
    wf = OnboardingWorkflow(tenant="acme", market="PT", executors=executors)
    with pytest.raises(OnboardingError, match="resumable"):
        wf.run()
    assert wf.compensate() == "compensated"
    # widget_keys compensation missing is SURFACED, not swallowed
    assert any("widget_keys" in e for e in wf.compensation_errors)
    assert any("site_provision" in e for e in wf.compensation_errors)
    assert "unregister" in comp


def test_workflow_cannot_resume_live():
    wf = OnboardingWorkflow(tenant="acme", market="PT",
                            executors=exec_all([]))
    wf.run()
    with pytest.raises(OnboardingError, match="cannot resume"):
        wf.resume()


# ---------------- stakeholders ----------------

def test_stakeholder_lifecycle_and_permissions():
    reg = StakeholderRegistry(tenant="acme")
    s = reg.invite(email="ops@acme.pt", role="dispatcher")
    assert s.status == "invited"
    assert s.can("dispatch.manage")
    assert not s.can("billing.manage")          # least privilege
    reg.activate("ops@acme.pt")
    reg.suspend("ops@acme.pt", reason="leave")
    reg.reinstate("ops@acme.pt")
    reg.revoke("ops@acme.pt", reason="offboarded")
    assert len(reg.active()) == 0


def test_driver_activation_requires_kyc():
    reg = StakeholderRegistry(tenant="acme")
    reg.invite(email="driver@acme.pt", role="driver")
    with pytest.raises(StakeholderError, match="KYC"):
        reg.activate("driver@acme.pt")
    reg.mark_kyc_verified("driver@acme.pt")
    reg.activate("driver@acme.pt")
    assert reg.active()[0].role == "driver"


def test_duplicate_invite_rejected():
    reg = StakeholderRegistry(tenant="acme")
    reg.invite(email="a@acme.pt", role="finance")
    with pytest.raises(StakeholderError, match="already"):
        reg.invite(email="a@acme.pt", role="dispatcher")


def test_auditor_is_read_only():
    reg = StakeholderRegistry(tenant="acme")
    s = reg.invite(email="audit@acme.pt", role="auditor")
    assert all(p.endswith(".view") for p in s.permissions)


# ---------------- API keys ----------------

def test_key_issued_once_hashed_only():
    store = InMemoryApiKeyStore()
    plaintext, rec = issue_key(store, tenant="acme", label="erp",
                               scopes=frozenset({"bookings.manage"}), now=NOW)
    assert plaintext.startswith("lvy_")
    assert plaintext not in str(rec)           # plaintext never in record
    assert rec.key_hash and len(rec.key_hash) == 64


def test_key_validation_scopes_and_revocation():
    store = InMemoryApiKeyStore()
    plaintext, rec = issue_key(store, tenant="acme", label="pos",
                               scopes=frozenset({"rides.view"}), now=NOW)
    assert store.validate(plaintext, scope="rides.view", now=NOW).key_id == rec.key_id
    with pytest.raises(ApiKeyError, match="lacks scope"):
        store.validate(plaintext, scope="billing.manage", now=NOW)
    store.revoke(rec.key_id, NOW)
    with pytest.raises(ApiKeyError, match="revoked"):
        store.validate(plaintext, scope="rides.view", now=NOW)


def test_key_expiry():
    store = InMemoryApiKeyStore()
    plaintext, _ = issue_key(store, tenant="acme", label="t",
                             scopes=frozenset({"rides.view"}),
                             ttl=timedelta(hours=1), now=NOW)
    with pytest.raises(ApiKeyError, match="expired"):
        store.validate(plaintext, scope="rides.view",
                       now=NOW + timedelta(hours=2))


def test_rotation_grace_window():
    store = InMemoryApiKeyStore()
    old_plain, _ = issue_key(store, tenant="acme", label="v1",
                             scopes=frozenset({"rides.view"}), now=NOW)
    new_plain, _ = store.rotate(old_plain, label="v2",
                                scopes=frozenset({"rides.view"}), now=NOW)
    # old key still validates during grace
    assert store.validate(old_plain, scope="rides.view",
                          now=NOW + timedelta(hours=1))
    # and the new key works immediately
    assert store.validate(new_plain, scope="rides.view", now=NOW)
    with pytest.raises(ApiKeyError, match="unknown key"):
        store.rotate("lvy_forged", label="x", scopes=frozenset({"a"}), now=NOW)


def test_sdk_config_https_and_market():
    cfg = sdk_config(tenant="acme", market="PT",
                     base_url="https://api.liveryos.example",
                     scopes=frozenset({"bookings.manage"}))
    assert cfg.currency == "EUR" and cfg.endpoint.startswith("https://")
    with pytest.raises(ApiKeyError, match="https"):
        sdk_config(tenant="acme", market="PT", base_url="http://x",
                   scopes=frozenset({"a"}))


# ---------------- preflight ----------------

def test_preflight_blocks_golive_on_required_failure():
    report = run_preflight(tenant="acme", market="PT", checkers={
        "postgres": lambda t, m: CheckResult("postgres", True, "ok"),
        "keycloak": lambda t, m: CheckResult("keycloak", True, "ok"),
        "payment_rails": lambda t, m: CheckResult("payment_rails", False,
                                                  "stripe keys missing"),
        "telephony": lambda t, m: CheckResult("telephony", False, "no pool"),
    })
    assert report.go_live_allowed is False
    assert "payment_rails" in report.blocking
    assert "telephony" in report.degraded     # optional failure degrades


def test_preflight_missing_checker_fails_closed():
    report = run_preflight(tenant="acme", market="PT", checkers={})
    assert report.go_live_allowed is False
    assert "postgres" in report.blocking      # unverified is not working


def test_preflight_checker_exception_fails_closed():
    report = run_preflight(tenant="acme", market="PT", checkers={
        "postgres": lambda t, m: CheckResult("postgres", True, "ok"),
        "keycloak": lambda t, m: CheckResult("keycloak", True, "ok"),
        "payment_rails": lambda t, m: 1 / 0,
    })
    assert report.go_live_allowed is False
    assert "payment_rails" in report.blocking


def test_preflight_allows_golive_when_required_pass():
    report = run_preflight(tenant="acme", market="PT", checkers={
        s: (lambda t, m, s=s: CheckResult(s, True, "ok"))
        for s in ("postgres", "keycloak", "payment_rails")
    })
    assert report.go_live_allowed is True
    assert sorted(report.degraded) == ["jev", "metabase", "telephony"]
