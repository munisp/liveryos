"""K8s/Cilium manifest structural tests — the zero-trust claims are
validated, not asserted. Every manifest is parsed and the security
invariants are checked against the actual YAML."""
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
K8S = ROOT / "infra" / "k8s"


def load_all():
    docs = {}
    for f in sorted(K8S.glob("*.yaml")):
        with open(f) as fh:
            docs[f.name] = [d for d in yaml.safe_load_all(fh) if d]
    return docs


DOCS = load_all()


def cilium_policies():
    return [(name, d) for name, docs in DOCS.items() for d in docs
            if d.get("kind") == "CiliumNetworkPolicy"]


def test_all_manifests_parse():
    assert set(DOCS) >= {"namespace.yaml", "cilium-default-deny.yaml",
                         "cilium-allow-web.yaml", "cilium-allow-workers.yaml",
                         "hubble-values.yaml", "autoscaling.yaml"}
    for name, docs in DOCS.items():
        assert docs, f"{name} is empty"


def test_default_deny_is_truly_default():
    deny = [d for _, d in cilium_policies()
            if d["metadata"]["name"] == "default-deny-all"]
    assert len(deny) == 1
    spec = deny[0]["spec"]
    assert spec["endpointSelector"] == {}            # every pod
    assert spec["ingress"] == [{}]                   # deny all ingress
    assert spec["egress"] == [{}]                    # deny all egress


def test_namespace_enforces_restricted_pod_security():
    ns = DOCS["namespace.yaml"][0]
    labels = ns["metadata"]["labels"]
    assert labels["pod-security.kubernetes.io/enforce"] == "restricted"


def test_every_policy_is_namespaced_in_liveryos():
    for fname, d in cilium_policies():
        assert d["metadata"]["namespace"] == "liveryos", fname


def test_no_world_open_ingress():
    """No policy may open ingress to the world — Cilium 'world' entity
    on a datastore or worker is a finding."""
    for fname, d in cilium_policies():
        for rule in d["spec"].get("ingress") or []:
            entities = rule.get("fromEntities") or []
            assert "world" not in entities, \
                f"{fname}: ingress from world is forbidden"
            assert "0.0.0.0/0" not in str(rule.get("fromCIDR") or ""), fname


def test_datastores_have_no_egress_policy():
    """Datastores initiate nothing — the allow-datastores policy must
    not grant egress (reply traffic is handled by conntrack)."""
    ds = [d for _, d in cilium_policies()
          if d["metadata"]["name"] == "allow-datastores"]
    assert len(ds) == 1
    assert "egress" not in ds[0]["spec"]


def test_workers_have_no_ingress():
    workers = [d for _, d in cilium_policies()
               if d["metadata"]["name"] == "allow-saga-workers"]
    assert len(workers) == 1
    assert "ingress" not in workers[0]["spec"]       # pull-based only


def test_partner_edge_cannot_reach_datastores():
    edge = [d for _, d in cilium_policies()
            if d["metadata"]["name"] == "allow-partner-edge"]
    assert len(edge) == 1
    egress_apps = {ep.get("matchLabels", {}).get("app")
                   for rule in edge[0]["spec"]["egress"]
                   for ep in rule.get("toEndpoints", [])}
    assert "postgres" not in egress_apps
    assert "tigerbeetle" not in egress_apps
    assert "redis" not in egress_apps
    assert "livery-web" in egress_apps               # quotes/bookings


def test_dns_egress_is_kube_dns_only():
    dns = [d for _, d in cilium_policies()
           if d["metadata"]["name"] == "allow-dns-egress"]
    assert len(dns) == 1
    eps = dns[0]["spec"]["egress"][0]["toEndpoints"]
    assert eps[0]["matchLabels"]["k8s:k8s-app"] == "kube-dns"


def test_hpa_bounds_and_asymmetric_behavior():
    hpa = [d for d in DOCS["autoscaling.yaml"]
           if d.get("kind") == "HorizontalPodAutoscaler"][0]
    spec = hpa["spec"]
    assert spec["minReplicas"] >= 2                  # latency floor
    assert spec["maxReplicas"] <= 100                # cost ceiling
    up = spec["behavior"]["scaleUp"]["stabilizationWindowSeconds"]
    down = spec["behavior"]["scaleDown"]["stabilizationWindowSeconds"]
    assert up < down                                 # fast up, slow down


def test_keda_scales_on_funds_flow_lag():
    so = [d for d in DOCS["autoscaling.yaml"]
          if d.get("kind") == "ScaledObject"][0]
    topics = {t["metadata"]["topic"] for t in so["spec"]["triggers"]}
    assert "funds.commands" in topics
    assert "funds.settlements" in topics
    assert so["spec"]["minReplicaCount"] >= 2
    assert so["spec"]["cooldownPeriod"] >= 300       # slow down money path


def test_hubble_observability_enabled():
    hv = yaml.safe_load(open(K8S / "hubble-values.yaml"))
    assert hv["hubble"]["enabled"] is True
    assert hv["hubble"]["relay"]["enabled"] is True
    metrics = hv["hubble"]["metrics"]["enabled"]
    assert any(m.startswith("flow") for m in metrics)
    assert hv["kubeProxyReplacement"] is True        # eBPF datapath
    assert hv["hostFirewall"]["enabled"] is True
