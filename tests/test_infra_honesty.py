"""Infrastructure honesty tests.

Validates:
- Cilium policies do not claim egress to services that do not exist in LiveryOS.
- Deferred register exists and covers all absent-but-claimed components.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
K8S = ROOT / "infra" / "k8s"
DOCS = ROOT / "docs"
COMPOSE = ROOT / "infra" / "docker-compose.yml"


def _load_manifests():
    docs = {}
    for f in sorted(K8S.glob("*.yaml")):
        with open(f) as fh:
            docs[f.name] = [d for d in yaml.safe_load_all(fh) if d]
    return docs


def _compose_services() -> set[str]:
    services: set[str] = set()
    text = COMPOSE.read_text(encoding="utf-8")
    in_services = False
    for line in text.splitlines():
        if line == "services:":
            in_services = True
            continue
        if in_services:
            if line.startswith("  ") and not line.startswith("    ") and line.strip().endswith(":"):
                svc = line.strip().rstrip(":")
                if svc != "services":
                    services.add(svc)
            elif line.strip() and not line.startswith("  "):
                in_services = False
    return services


def _egress_apps(policy: dict) -> set[str]:
    apps = set()
    for rule in policy.get("spec", {}).get("egress", []):
        for ep in rule.get("toEndpoints", []):
            app = ep.get("matchLabels", {}).get("app")
            if app:
                apps.add(app)
    return apps


def test_deferred_register_exists():
    reg = DOCS / "deferred-register.md"
    assert reg.exists(), "docs/deferred-register.md must exist"
    text = reg.read_text(encoding="utf-8")
    # Must cover all absent components
    for component in ("kafka", "temporal", "tigerbeetle", "openappsec", "fluvio", "permify", "neo4j"):
        assert component.lower() in text.lower(), f"deferred-register.md must mention {component}"


def test_cilium_web_does_not_claim_kafka():
    docs = _load_manifests()
    web = [d for d in docs.get("cilium-allow-web.yaml", [])
           if d.get("metadata", {}).get("name") == "allow-web"]
    assert len(web) == 1
    apps = _egress_apps(web[0])
    assert "kafka" not in apps, "allow-web must not claim kafka egress (no kafka service in LO)"


def test_cilium_workers_do_not_claim_absent_services():
    docs = _load_manifests()
    workers = [d for d in docs.get("cilium-allow-workers.yaml", [])
               if d.get("metadata", {}).get("name") == "allow-saga-workers"]
    assert len(workers) == 1
    apps = _egress_apps(workers[0])
    for svc in ("kafka", "temporal"):
        assert svc not in apps, f"allow-saga-workers must not claim {svc} egress (no such service in LO)"
    # TigerBeetle is ADOPTED (docs/deferred-register.md): the ledger of
    # record runs as a compose service and workers MUST have egress to it.
    assert "tigerbeetle" in apps, \
        "allow-saga-workers must have tigerbeetle egress (ledger of record)"


def test_cilium_partner_edge_does_not_claim_kafka():
    docs = _load_manifests()
    edge = [d for d in docs.get("cilium-allow-workers.yaml", [])
            if d.get("metadata", {}).get("name") == "allow-partner-edge"]
    assert len(edge) == 1
    apps = _egress_apps(edge[0])
    assert "kafka" not in apps, "allow-partner-edge must not claim kafka egress (no kafka service in LO)"


def test_datastores_policy_only_covers_real_services():
    docs = _load_manifests()
    ds = [d for d in docs.get("cilium-allow-workers.yaml", [])
          if d.get("metadata", {}).get("name") == "allow-datastores"]
    assert len(ds) == 1
    expressions = ds[0]["spec"]["endpointSelector"]["matchExpressions"]
    values = set()
    for expr in expressions:
        if expr.get("key") == "app" and expr.get("operator") == "In":
            values.update(expr.get("values", []))
    real_services = _compose_services()
    # Map Cilium app labels to compose service names that provide them.
    # postgres is served by livery-db; redis and tigerbeetle are their
    # own services.
    label_to_service = {"postgres": "livery-db", "redis": "redis",
                        "tigerbeetle": "tigerbeetle"}
    for svc in values:
        mapped = label_to_service.get(svc, svc)
        assert mapped in real_services, (
            f"allow-datastores claims {svc!r} but no matching service in compose"
        )


def test_manifests_still_parse():
    docs = _load_manifests()
    assert "cilium-allow-web.yaml" in docs
    assert "cilium-allow-workers.yaml" in docs
    for name, doc_list in docs.items():
        assert doc_list, f"{name} is empty or unparseable"
