"""Phase AV — Keycloak federation pair structural validation.

No Docker required: we parse the realm JSONs and the compose file to
verify the federation wiring is internally consistent.
"""

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
REALM_LO = ROOT / "infra" / "keycloak" / "realm-liveryos.json"
REALM_CE = ROOT / "infra" / "keycloak" / "realm-concierge-engine.json"
COMPOSE = ROOT / "infra" / "docker-compose.keycloak-pair.yml"


def _read_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def _read_yaml(p: Path):
    return yaml.safe_load(p.read_text(encoding="utf-8"))


# --- realm JSON parseability --------------------------------------------------

def test_realm_liveryos_parses():
    data = _read_json(REALM_LO)
    assert data["realm"] == "liveryos"
    assert data["enabled"] is True


def test_realm_concierge_engine_parses():
    data = _read_json(REALM_CE)
    assert data["realm"] == "concierge-engine"
    assert data["enabled"] is True


# --- federation alias / issuer consistency ------------------------------------

def test_federation_alias_present_in_ce_realm():
    data = _read_json(REALM_CE)
    idps = data.get("identityProviders", [])
    aliases = [p["alias"] for p in idps]
    assert "liveryos" in aliases, f"CE realm missing liveryos IdP alias; found {aliases}"


def test_federation_issuer_points_at_liveryos_realm():
    data = _read_json(REALM_CE)
    idp = next(p for p in data["identityProviders"] if p["alias"] == "liveryos")
    config = idp["config"]
    assert config["issuer"] == "http://keycloak-liveryos:8080/realms/liveryos"
    assert config["jwksUrl"] == "http://keycloak-liveryos:8080/realms/liveryos/protocol/openid-connect/certs"
    assert config["tokenUrl"] == "http://keycloak-liveryos:8080/realms/liveryos/protocol/openid-connect/token"
    assert config["authorizationUrl"] == "http://keycloak-liveryos:8080/realms/liveryos/protocol/openid-connect/auth"


def test_federation_client_id_matches_liveryos_client():
    """The CE IdP config's clientId must exist as a client in the liveryos realm."""
    ce = _read_json(REALM_CE)
    lo = _read_json(REALM_LO)
    idp = next(p for p in ce["identityProviders"] if p["alias"] == "liveryos")
    ce_client_id = idp["config"]["clientId"]
    lo_client_ids = {c["clientId"] for c in lo.get("clients", [])}
    assert ce_client_id in lo_client_ids, (
        f"CE IdP clientId '{ce_client_id}' not found in liveryos clients {lo_client_ids}"
    )


# --- client scopes / mappers parity -------------------------------------------

def test_idp_mappers_mirror_liveryos_claims():
    """CE identity-provider mappers must reference claims that liveryos clients emit."""
    ce = _read_json(REALM_CE)
    lo = _read_json(REALM_LO)

    # Collect hardcoded claim names from the liveryos realm
    lo_claims = set()
    for client in lo.get("clients", []):
        for mapper in client.get("protocolMappers", []):
            if mapper.get("protocolMapper") == "oidc-hardcoded-claim-mapper":
                lo_claims.add(mapper["config"]["claim.name"])

    # Collect mapped claims from CE IdP mappers
    ce_mapped = set()
    for mapper in ce.get("identityProviderMappers", []):
        if mapper.get("identityProviderAlias") == "liveryos":
            cfg = mapper.get("config", {})
            if "claim" in cfg:
                ce_mapped.add(cfg["claim"])

    # org_id and org_name must be mapped
    assert "org_id" in ce_mapped, f"org_id not mapped in CE IdP; mapped: {ce_mapped}"
    assert "org_name" in ce_mapped, f"org_name not mapped in CE IdP; mapped: {ce_mapped}"
    # Every mapped claim must exist in liveryos
    for claim in ce_mapped:
        assert claim in lo_claims, (
            f"CE maps claim '{claim}' but liveryos realm does not emit it"
        )


# --- service-account client for HMAC webhooks ---------------------------------

def test_ce_has_service_account_for_webhooks():
    data = _read_json(REALM_CE)
    clients = data.get("clients", [])
    webhook_clients = [c for c in clients if c["clientId"] == "liveryos-webhooks"]
    assert len(webhook_clients) == 1, (
        f"Expected exactly one 'liveryos-webhooks' client; found {len(webhook_clients)}"
    )
    wc = webhook_clients[0]
    assert wc["serviceAccountsEnabled"] is True
    assert wc["publicClient"] is False
    assert wc["standardFlowEnabled"] is False
    assert wc["directAccessGrantsEnabled"] is False


# --- compose file references both realm files ---------------------------------

def test_compose_references_both_realm_files():
    compose = _read_yaml(COMPOSE)
    services = compose.get("services", {})
    mounts = []
    for svc in services.values():
        for vol in svc.get("volumes", []):
            mounts.append(vol.split(":")[0])
    assert "./keycloak/realm-liveryos.json" in mounts, (
        "compose does not mount realm-liveryos.json"
    )
    assert "./keycloak/realm-concierge-engine.json" in mounts, (
        "compose does not mount realm-concierge-engine.json"
    )


def test_compose_has_two_keycloak_services():
    compose = _read_yaml(COMPOSE)
    services = compose.get("services", {})
    kc_services = [name for name, svc in services.items() if "keycloak" in svc.get("image", "")]
    assert len(kc_services) == 2, f"Expected 2 Keycloak services; found {kc_services}"


def test_compose_isolated_network():
    compose = _read_yaml(COMPOSE)
    networks = compose.get("networks", {})
    assert "keycloak-pair" in networks
    assert networks["keycloak-pair"]["driver"] == "bridge"


# --- realm security baselines -------------------------------------------------

def test_both_realms_have_brute_force_protection():
    for path in (REALM_LO, REALM_CE):
        data = _read_json(path)
        assert data.get("bruteForceProtected") is True, f"{path.name} missing bruteForceProtected"
        assert data.get("failureFactor") == 5, f"{path.name} failureFactor != 5"


def test_both_realms_have_events_enabled():
    for path in (REALM_LO, REALM_CE):
        data = _read_json(path)
        assert data.get("eventsEnabled") is True, f"{path.name} events not enabled"
