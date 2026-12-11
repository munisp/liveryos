#!/usr/bin/env bash
# Live CE <-> LiveryOS pair test (Phase AF) — REAL binaries, REAL TLS,
# REAL HMAC webhooks, REAL scoped partner keys. The only stubs are the
# JWKS (checked-in test keypair instead of Keycloak) and the CA (local
# openssl CA instead of a public one).
#
#   CE core-api (webhook)  <-HMAC events--  LiveryOS partner-api (TLS)
#   CE paircheck (client)  --quote/book-->  LiveryOS partner-api
#
# Requirements: go (GOTOOLCHAIN-compatible with core-api), openssl,
# python3. Usage: scripts/pair_test.sh [go-binary]
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CE_ROOT="${CE_ROOT:-/mnt/agents/output/concierge-engine/services/core-api}"
GO="${1:-go}"
WORK="$(mktemp -d /tmp/pairtest.XXXXXX)"
WEBHOOK_SECRET="pair-test-webhook-secret"
API_KEY="liv_pairtest_key_01"
OPS_KEY="liv_pairtest_ops_01"
CE_PORT=18099
API_PORT=8443
JWKS_PORT=8180
PIDS=()

cleanup() { for p in "${PIDS[@]:-}"; do kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT
step() { printf '\n=== %s ===\n' "$*"; }

step "local CA + TLS cert for the partner API"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 \
  -keyout "$WORK/ca.key" -out "$WORK/ca.pem" -subj "/CN=pair-test-ca" 2>/dev/null
openssl req -newkey rsa:2048 -nodes \
  -keyout "$WORK/srv.key" -out "$WORK/srv.csr" -subj "/CN=localhost" 2>/dev/null
printf "subjectAltName=DNS:localhost,DNS:127.0.0.1\n" > "$WORK/san.ext"
openssl x509 -req -in "$WORK/srv.csr" -CA "$WORK/ca.pem" -CAkey "$WORK/ca.key" \
  -CAcreateserial -days 1 -extfile "$WORK/san.ext" -out "$WORK/srv.pem" 2>/dev/null

step "JWKS stub (test keypair)"
python3 "$ROOT/scripts/jwks_stub.py" $JWKS_PORT > "$WORK/jwks.log" 2>&1 &
PIDS+=($!)
sleep 1

step "CE core-api (webhook receiver + projection)"
(cd "$CE_ROOT" && "$GO" build -o "$WORK/core-api" ./cmd/core-api)
(cd "$CE_ROOT" && "$GO" build -o "$WORK/paircheck" ./cmd/paircheck)
CE_LIVERYOS_WEBHOOK_SECRET="$WEBHOOK_SECRET" \
CE_LIVERYOS_PARTNER_URL="https://localhost:$API_PORT" \
CE_LIVERYOS_PARTNER_KEY="$API_KEY" \
CE_LIVERYOS_PARTNER_CA="$WORK/ca.pem" \
CE_LIVERYOS_MARKET=PT \
CE_LISTEN_ADDR=":$CE_PORT" CE_RATE_LIMIT=off \
  "$WORK/core-api" > "$WORK/ce.log" 2>&1 &
PIDS+=($!)

step "LiveryOS partner API (TLS + drain to CE)"
PORT=$API_PORT \
LIVERYOS_JWKS_URL="http://127.0.0.1:$JWKS_PORT/jwks" \
LIVERYOS_ALLOWED_ISSUERS="https://keycloak.liveryos.example/realms/lisboa_prime" \
LIVERYOS_DEV_API_KEYS="$API_KEY:lisboa_prime:quotes.request,bookings.create;$OPS_KEY:lisboa_prime:ops.dispatch,ops.billing,ops.admin" \
LIVERYOS_DB_PATH="$WORK/seam.db" \
LIVERYOS_CE_WEBHOOK_URL="http://127.0.0.1:$CE_PORT/webhooks/liveryos" \
LIVERYOS_WEBHOOK_SECRET="$WEBHOOK_SECRET" \
LIVERYOS_TLS_CERT="$WORK/srv.pem" LIVERYOS_TLS_KEY="$WORK/srv.key" \
  python3 "$ROOT/scripts/serve_partner_api.py" > "$WORK/api.log" 2>&1 &
PIDS+=($!)

step "waiting for both services"
for i in $(seq 1 30); do
  grep -q "listening" "$WORK/ce.log" 2>/dev/null && \
  grep -q "partner API on https" "$WORK/api.log" 2>/dev/null && break
  sleep 1
done
grep -q "liveryos webhook: POST /webhooks/liveryos wired" "$WORK/ce.log"
grep -q "partner API on https" "$WORK/api.log"
grep -q "draining to" "$WORK/api.log"
grep -q "seam stores durable" "$WORK/api.log"   # Phase AJ: sqlite wired

step "paircheck: quote -> booking -> idempotent retry (over TLS, X-Api-Key)"
PAIR_BASE_URL="https://localhost:$API_PORT" PAIR_API_KEY="$API_KEY" \
PAIR_CA_CERT="$WORK/ca.pem" PAIR_MARKET=PT "$WORK/paircheck" | tee "$WORK/pair.log"
grep -q PAIRCHECK_OK "$WORK/pair.log"

step "event delivery: booking.created must reach CE (no retries, no dead-letters)"
sleep 3
if grep -qE "DEAD-LETTER|retry evt" "$WORK/api.log"; then
  echo "FAIL: outbox errors:"; grep -E "DEAD-LETTER|retry evt" "$WORK/api.log"; exit 1
fi
grep -q "queued booking.created" "$WORK/api.log"

step "negative: unsigned webhook POST is refused"
code=$(curl -s -o /dev/null -w "%{http_code}" -X POST \
  "http://127.0.0.1:$CE_PORT/webhooks/liveryos" -d '{}')
[ "$code" = "400" ]

step "negative: bad API key is refused"
bad=$(curl -sk -o /dev/null -w "%{http_code}" -X POST \
  "https://localhost:$API_PORT/api/partner/quotes" \
  --cacert "$WORK/ca.pem" -H "X-Api-Key: liv_wrong" \
  -H "Content-Type: application/json" -d '{}')
[ "$bad" = "403" ]

step "full product loop: CE request -> farm-in -> assign -> settle -> CE reads 'settled'"
CE_API="http://127.0.0.1:$CE_PORT"
TENANT_JSON=$(curl -s -X POST "$CE_API/v1/platform/tenants" -H "Content-Type: application/json" -d '{
  "slug": "pair-tenant", "name": "Pair Tenant", "archetype": "flagship",
  "pricing_rules": {"currency": "EUR", "deposit_pct": 0.3,
                    "quote_ttl_seconds": 3600, "platform_fee_pct": 0.03}}')
TENANT_ID=$(python3 -c "import json,sys;print(json.load(sys.stdin)['id'])" <<< "$TENANT_JSON")
CLIENT=$(curl -s -X POST "$CE_API/v1/clients/resolve" -H "X-Tenant-ID: $TENANT_ID" \
  -H "Content-Type: application/json" -d '{"email":"pair@example.com","name":"Pair"}')
CLIENT_ID=$(python3 -c "import json,sys;print(json.load(sys.stdin)['client']['id'])" <<< "$CLIENT")
PICKUP=$(python3 -c "import time;print(int(time.time())+86400)")
SR=$(curl -s -X POST "$CE_API/v1/requests" -H "X-Tenant-ID: $TENANT_ID" \
  -H "Content-Type: application/json" -d "{
  \"client_id\": \"$CLIENT_ID\", \"idempotency_key\": \"pair-req-1\",
  \"items\": [{\"vertical\": \"CHAUFFEUR_POINT_TO_POINT\",
              \"pickup_address\": \"R. Augusta 120, Lisboa\",
              \"dropoff_address\": \"Aeroporto Humberto Delgado\",
              \"pickup_at\": $PICKUP, \"passengers\": 2}]}")
SR_ID=$(python3 -c "import json,sys;print(json.load(sys.stdin)['id'])" <<< "$SR")
ITEM_ID=$(python3 -c "import json,sys;print(json.load(sys.stdin)['items'][0]['id'])" <<< "$SR")

FI=$(curl -s -X POST "$CE_API/v1/requests/$SR_ID/farm-in" -H "X-Tenant-ID: $TENANT_ID" \
  -H "Content-Type: application/json" -d "{\"item_id\": \"$ITEM_ID\"}")
BOOKING_ID=$(python3 -c "import json,sys;print(json.load(sys.stdin)['booking_id'])" <<< "$FI")
echo "farmed: booking $BOOKING_ID ($(python3 -c "import json,sys;d=json.load(sys.stdin);print(d['amount_minor'],d['currency'])" <<< "$FI"))"

STATUS=$(curl -s "$CE_API/v1/requests/$SR_ID/farm-ins" -H "X-Tenant-ID: $TENANT_ID" | python3 -c "import json,sys;print(json.load(sys.stdin)[0]['status'])")
[ "$STATUS" = "created" ] || { echo "FAIL: pre-event status $STATUS"; exit 1; }

step "Phase AJ live: restart partner-api mid-lifecycle — booking, keys and outbox must survive"
kill "${PIDS[2]}"; sleep 1   # the first partner-api instance
PORT=$API_PORT \
LIVERYOS_JWKS_URL="http://127.0.0.1:$JWKS_PORT/jwks" \
LIVERYOS_ALLOWED_ISSUERS="https://keycloak.liveryos.example/realms/lisboa_prime" \
LIVERYOS_DEV_API_KEYS="$API_KEY:lisboa_prime:quotes.request,bookings.create;$OPS_KEY:lisboa_prime:ops.dispatch,ops.billing,ops.admin" \
LIVERYOS_DB_PATH="$WORK/seam.db" \
LIVERYOS_CE_WEBHOOK_URL="http://127.0.0.1:$CE_PORT/webhooks/liveryos" \
LIVERYOS_WEBHOOK_SECRET="$WEBHOOK_SECRET" \
LIVERYOS_TLS_CERT="$WORK/srv.pem" LIVERYOS_TLS_KEY="$WORK/srv.key" \
  python3 "$ROOT/scripts/serve_partner_api.py" >> "$WORK/api.log" 2>&1 &
PIDS+=($!)
sleep 2
grep -c "seam stores durable" "$WORK/api.log" | grep -q 2   # second boot also durable

curl -sk --cacert "$WORK/ca.pem" -X POST "https://localhost:$API_PORT/api/ops/trips/assign" \
  -H "X-Api-Key: $OPS_KEY" -H "Content-Type: application/json" \
  -d "{\"booking_id\": \"$BOOKING_ID\", \"driver_id\": \"drv_pair\", \"vehicle_plate\": \"PT-00-PR\"}" > /dev/null
curl -sk --cacert "$WORK/ca.pem" -X POST "https://localhost:$API_PORT/api/ops/invoices/paid" \
  -H "X-Api-Key: $OPS_KEY" -H "Content-Type: application/json" \
  -d "{\"booking_id\": \"$BOOKING_ID\", \"invoice_id\": \"inv_pair_1\"}" > /dev/null

for i in $(seq 1 15); do
  sleep 1
  STATUS=$(curl -s "$CE_API/v1/requests/$SR_ID/farm-ins" -H "X-Tenant-ID: $TENANT_ID" | python3 -c "import json,sys;print(json.load(sys.stdin)[0]['status'])")
  [ "$STATUS" = "settled" ] && break
done
[ "$STATUS" = "settled" ] || { echo "FAIL: CE status $STATUS after settle (want settled)"; exit 1; }
echo "CE farm-in status progressed: created -> settled (via verified webhook events)"

if grep -qE "DEAD-LETTER|retry evt" "$WORK/api.log"; then
  echo "FAIL: outbox errors:"; grep -E "DEAD-LETTER|retry evt" "$WORK/api.log"; exit 1
fi

step "Phase AK/AL live: operator surface + correlation"
# LiveryOS health: all 3 lifecycle events delivered (survived the restart)
HEALTH=$(curl -sk --cacert "$WORK/ca.pem" \
  "https://localhost:$API_PORT/api/ops/health" -H "X-Api-Key: $OPS_KEY")
echo "$HEALTH" | python3 -c "
import json,sys
d=json.load(sys.stdin)
assert d['status']=='ok', d
assert d['outbox']['delivered']>=3, d['outbox']
assert d['outbox']['dead_lettered']==0, d['outbox']
print('health ok:', d['outbox'])"
# dead-letter queue is inspectable and empty
curl -sk --cacert "$WORK/ca.pem" \
  "https://localhost:$API_PORT/api/ops/outbox/dead-letters" -H "X-Api-Key: $OPS_KEY" \
  | grep -q '"dead_letters": \[\]'
# correlation id echoes (caller-supplied)
code=$(curl -sk --cacert "$WORK/ca.pem" -o /dev/null -w "%{http_code}" \
  -D "$WORK/corr.h" -X POST "https://localhost:$API_PORT/api/partner/quotes" \
  -H "X-Api-Key: $API_KEY" -H "X-Correlation-Id: pair-corr-7" \
  -H "Content-Type: application/json" \
  -d "{\"pickup\":\"A\",\"dropoff\":\"B\",\"pickup_at\":\"2030-01-01T10:00:00Z\",\"passengers\":1,\"service_type\":\"transport\",\"currency\":\"EUR\",\"correlation_id\":\"pair-corr-7\"}")
[ "$code" = "200" ] && grep -qi "X-Correlation-Id: pair-corr-7" "$WORK/corr.h"
grep -q '"correlation_id": "pair-corr-7"' "$WORK/api.log"
# CE webhook stats: 3 lifecycle events processed, none rejected
curl -s "http://127.0.0.1:$CE_PORT/webhooks/liveryos/stats" | python3 -c "
import json,sys
d=json.load(sys.stdin)
assert d['processed']>=3, d
assert d['rejected']==1, d   # the unsigned-negative earlier in this script
assert d['projection_refused']==0, d
print('ce webhook stats ok:', d)"
# structured event logs on the CE side join on event ids
grep -q "partnerbridge: event .* type=booking.created .* processed" "$WORK/ce.log"

echo
echo "PAIR TEST PASSED (full lifecycle + restart durability + operator surface) — logs in $WORK"
