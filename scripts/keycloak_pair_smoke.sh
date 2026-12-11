#!/usr/bin/env bash
# Keycloak federation pair smoke test (Phase AV).
# Brings up the isolated pair, validates:
#   1) Both realms serve .well-known/openid-configuration (200 + JSON)
#   2) The CE realm's identity-provider alias resolves to the liveryos realm
#   3) The liveryos realm's client is reachable
# Tears down regardless of outcome.
#
# When docker is unavailable this prints SKIP and exits 0 — no false
# negatives in CI environments that lack the Docker daemon.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
COMPOSE="$ROOT/infra/docker-compose.keycloak-pair.yml"
KC_LO="http://localhost:18080"
KC_CE="http://localhost:18081"
REALM_LO="liveryos"
REALM_CE="concierge-engine"

# --- honest skip when docker is absent ----------------------------------------
if ! command -v docker &>/dev/null || ! docker info &>/dev/null; then
  echo "SKIP: docker daemon not available (Phase AV smoke test needs Docker)"
  exit 0
fi

cleanup() {
  docker compose -f "$COMPOSE" down --volumes --remove-orphans >/dev/null 2>&1 || true
}
trap cleanup EXIT

step() { printf '\n=== %s ===\n' "$*"; }

step "boot Keycloak pair"
docker compose -f "$COMPOSE" up -d --wait

# generous wait for import + health (docker compose --wait handles healthchecks,
# but the realm import can take a few seconds after the container reports ready)
sleep 5

step "well-known: liveryos realm"
lo_wellknown=$(curl -sf "$KC_LO/realms/$REALM_LO/.well-known/openid-configuration" || true)
if [ -z "$lo_wellknown" ]; then
  echo "FAIL: liveryos .well-known unreachable"
  exit 1
fi
printf '%s' "$lo_wellknown" | python3 -c "import json,sys; d=json.load(sys.stdin); assert 'issuer' in d"
echo "  issuer: $(printf '%s' "$lo_wellknown" | python3 -c "import json,sys; print(json.load(sys.stdin)['issuer'])")"

step "well-known: concierge-engine realm"
ce_wellknown=$(curl -sf "$KC_CE/realms/$REALM_CE/.well-known/openid-configuration" || true)
if [ -z "$ce_wellknown" ]; then
  echo "FAIL: concierge-engine .well-known unreachable"
  exit 1
fi
printf '%s' "$ce_wellknown" | python3 -c "import json,sys; d=json.load(sys.stdin); assert 'issuer' in d"
echo "  issuer: $(printf '%s' "$ce_wellknown" | python3 -c "import json,sys; print(json.load(sys.stdin)['issuer'])")"

step "federation alias resolves in CE realm"
# Keycloak admin API: list identity providers for the CE realm
# We use the admin credentials from the compose env defaults
idp_list=$(curl -sf \
  "$KC_CE/admin/realms/$REALM_CE/identity-provider/instances" \
  -H "Authorization: Bearer $(curl -sf -X POST \
    "$KC_CE/realms/master/protocol/openid-connect/token" \
    -H "Content-Type: application/x-www-form-urlencoded" \
    -d "grant_type=password&client_id=admin-cli&username=admin&password=changeme" \
    | python3 -c "import json,sys; print(json.load(sys.stdin)['access_token'])")" \
  || true)

if [ -z "$idp_list" ]; then
  echo "FAIL: could not list CE identity providers"
  exit 1
fi

printf '%s' "$idp_list" | python3 -c "
import json,sys
providers = json.load(sys.stdin)
aliases = {p['alias'] for p in providers}
assert 'liveryos' in aliases, f'liveryos alias missing; found {aliases}'
provider = next(p for p in providers if p['alias'] == 'liveryos')
assert provider['providerId'] == 'oidc', provider
assert provider['enabled'] is True, provider
print('  alias: liveryos (oidc, enabled)')
"

step "liveryos realm has concierge-engine client"
clients=$(curl -sf \
  "$KC_LO/admin/realms/$REALM_LO/clients" \
  -H "Authorization: Bearer $(curl -sf -X POST \
    "$KC_LO/realms/master/protocol/openid-connect/token" \
    -H "Content-Type: application/x-www-form-urlencoded" \
    -d "grant_type=password&client_id=admin-cli&username=admin&password=changeme" \
    | python3 -c "import json,sys; print(json.load(sys.stdin)['access_token'])")" \
  || true)

if [ -z "$clients" ]; then
  echo "FAIL: could not list liveryos clients"
  exit 1
fi

printf '%s' "$clients" | python3 -c "
import json,sys
clients = json.load(sys.stdin)
client_ids = {c['clientId'] for c in clients}
assert 'concierge-engine' in client_ids, f'concierge-engine client missing; found {client_ids}'
print('  clientId: concierge-engine')
"

echo
echo "KEYCLOAK PAIR SMOKE PASSED (federation alias resolves, both realms healthy)"
