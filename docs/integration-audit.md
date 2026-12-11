# LiveryOS Integration Audit — Stage AX (final)

Honest register of every external seam: proven-verified (tests) vs env-blocked
(with exactly what credential/host unblocks it). No hype.

---

## 1. CE farm_in ↔ LiveryOS affiliate

**Seam**: CE pushes farmed bookings via `POST /api/method/livery_core.api.partner_sync.sync_farm_in_booking`.

- **Proven-verified** (`tests/test_frappe_integration.py`, `tests/test_partner_http.py`):
  - Idempotent sync: retry with same `booking_id` returns existing ride, never duplicates.
  - Legal transition graph enforced: `apply_ops_assign` and `apply_ops_settle` walk `QUOTED→ASSIGNED→…→INVOICED` with per-hop saves.
  - `livery_booking_id` links Livery Ride ↔ Sales Order ↔ CE projection.
- **Env-blocked**: Live CE endpoint + `livery_farm_in_customer` / `livery_farm_in_item` site config must point to real ERPNext masters. Unconfigured → `SyncNotConfigured` (fail-closed).

## 2. HMAC webhooks + projector idempotency

**Seam**: LiveryOS outbox → CE subscriber (`POST /webhooks/liveryos`).

- **Proven-verified** (`tests/test_frappe_integration.py`, `tests/test_outbox.py`):
  - Outbox append is idempotent by `event_id` (DocType name = UUID, duplicate insert raises).
  - Dispatcher: exponential backoff (1s→300s cap), dead-letter after 8 attempts, loud on dead-letter.
  - Webhook deliver signs payload with `X-LiveryOS-Signature: sha256=<HMAC>`; subscriber verifies + dedupes on `event_id`.
- **Env-blocked**: `livery_ce_webhook_url` + `livery_webhook_secret` in site config. Unconfigured → `OutboxNotWired` (events stay queued, nothing pretends delivery).

## 3. Keycloak federation pair

**Seam**: CE authenticates to LiveryOS via OIDC brokered through Keycloak.

- **Proven-verified** (`tests/test_phase_av.py`, `tests/test_jwks.py`):
  - Realm JSONs parse and are internally consistent (issuer, JWKS URL, token URL, auth URL).
  - CE realm has `liveryos` IdP alias with correct `clientId` mapped to liveryos realm client.
  - `org_id` / `org_name` hardcoded claims emitted by liveryos, mapped by CE IdP mappers.
  - `liveryos-webhooks` service-account client present (confidential, no public flows).
  - `JwksVerifier`: pure-Python RS256, kid cache with single refresh, `alg=none` / HS-confusion rejected, expiry/iat/nbf enforced.
  - Both realms have brute-force protection (`failureFactor=5`) and events enabled.
- **Env-blocked**: Keycloak host (`keycloak-liveryos:8080`, `keycloak-ce:8080`) must be reachable. Realm JSONs are mounted at boot via compose; no live realm = federation refused (JWKS fetch raises → `FederationError`).

## 4. WhatsApp Cloud API (Meta)

**Seam**: Outbound messages (templates + free-form text) + inbound webhook (delivery receipts + passenger replies).

- **Proven-verified** (`tests/test_phase_at.py`, `tests/test_phase_ax.py`):
  - `send_text` / `send_template`: transport-injected, returns provider `message_id`, `status="accepted"` (honest: not yet delivered).
  - Unconfigured (`phone_number_id` / `access_token` missing) → `WhatsAppNotConfigured`, never silent no-op.
  - **Inbound webhook** (new in Stage AX):
    - `X-Hub-Signature-256` verified with HMAC-SHA256 BEFORE any payload parsing; `hmac.compare_digest` constant-time compare; `sha256=` prefix required.
    - Invalid signature → `WhatsAppSignatureError` (refused, never processed).
    - GET `hub.challenge` verification supported for Meta webhook setup.
    - Status updates (`delivered` / `read` / `failed`) routed to matching `Livery Notification` record by `provider_message_id`.
    - `failed` status triggers fallback event (`notification.whatsapp_failed` with `fallback_channel: sms`) onto the outbox.
    - Inbound text messages emitted as `concierge.inbound_whatsapp` outbox events for the support queue.
    - Unconfigured (`whatsapp_app_secret` / `whatsapp_verify_token` missing) → honest error, never fake processing.
- **Env-blocked**: `whatsapp_access_token` + `whatsapp_phone_number_id` for outbound; `whatsapp_app_secret` + `whatsapp_verify_token` for inbound webhooks. All are site config. Missing any → fail-closed.

## 5. Traccar → Centrifugo ingest

**Seam**: Real-time vehicle positions: Traccar webhook/poll → PositionStore → CentrifugoPublisher.

- **Proven-verified** (`tests/test_position_ingest.py`, `tests/test_phase_at.py`):
  - `parse_traccar_webhook`: strict ISO-8601 parse, knots→km/h, rejects malformed payloads (`IngestError`).
  - `PositionStore`: latest+history with configurable max_history, deterministic ordering.
  - `CentrifugoPublisher`: transport-injected, broadcasts to `tenant:{slug}#positions`.
  - Fallback poll (`poll_traccar_fallback`, hooks.py hourly) covers missed webhooks; both paths produce identical `PositionFix` shape.
  - `geo_api.dispatch_map` / `ride_track`: honest empty FeatureCollection when store is unwired (`positions_wired: false`).
- **Env-blocked**: Traccar host + API token (`traccar_api_token`); Centrifugo API key + URL (`centrifugo_api_url`). Unwired → honest empty maps, no fake pins.

## 6. Payments / PSP adapters

**Seam**: Stripe (PT/EUR) + Paystack (NG/NGN) for authorize → capture → settle → payout.

- **Proven-verified** (`tests/test_payments.py`, `tests/test_funds.py`):
  - Gateway protocol: `authorize` / `capture` / `refund` with idempotency keys, transport-injected.
  - `GatewayResult`: normalized across providers; `CurrencyFenceError` on unsupported currency (no auto-convert).
  - Missing credentials → `NotConfiguredError` (refuse to charge, never free rides).
  - Funds saga: authorize→capture→settle→payout with compensation at every step; failed compensation → terminal `FAILED` state.
  - TigerBeetle ledger: integer minor units, uuid5 deterministic transfer IDs, `linked` atomic chains.
  - Reconciliation: four-category discrepancy report, NEVER auto-corrects.
- **Env-blocked**: Stripe secret key + Paystack secret key. Sandbox credentials required for integration tests against real PSP sandboxes.

## 7. ERPNext doctypes

**Seam**: LiveryOS custom app extends ERPNext via DocTypes, doc_events, fixtures.

- **Proven-verified** (`tests/test_frappe_integration.py`, `tests/test_phase_at2.py`):
  - `Livery Ride`: transition graph enforced at Document.validate; illegal jumps raise `IllegalTransition`.
  - `Livery Event Outbox`: append-only, idempotent by `event_id`, backoff + dead-letter.
  - `Livery Farm Settlement`: idempotent by `settlement_key`, duplicate retry returns existing row.
  - `Livery Driver Document`: verified docs protected from overwrite.
  - `Livery Payout Batch`: DRAFT→APPROVED→PAID workflow.
  - `Livery Lost Found`: LOST/FOUND → MATCHED with cross-kind + cross-tenant guards.
  - `Sales Order` / `Sales Invoice` / `Payment Entry` doc_events emit canonical events (booking.created, invoice.paid, etc.).
- **Env-blocked**: Real ERPNext bench with `bench --site … migrate` to install fixtures (`Custom Field`). DocType classes import `frappe.model.document.Document` (bench only); code is framework-free and pytest-able via `fake_frappe`.

## 8. Flutter apps + PWAs

**Seam**: Native mobile (Flutter) and progressive web apps consume LiveryOS APIs.

- **Proven-verified** (`tests/test_native_mobile.py`):
  - API contract tests: passenger history, receipt, rating, driver documents, dispatch map, ride track.
  - No cross-passenger leakage: filter by `passenger_contact` before render.
  - Honest labeling: `amount_label="quoted"` vs `"final"`, `positions_wired: false` when ingest unwired.
  - JWT token structure verified (RS256, claims, expiry).
  - Rate limiting: token-bucket per tenant+key, 429 with `retry_after`.
- **Env-blocked**: Real device builds require Flutter SDK + app signing certificates. PWA requires HTTPS origin + service worker registration. Both are build-time concerns, not runtime gaps.

---

## Summary: env-blocked register (5-line)

| Seam | Blocked by | Unblocks with |
|---|---|---|
| CE farm_in | `livery_farm_in_customer/item` site config | Real ERPNext Customer + Item masters |
| Outbox webhooks | `livery_ce_webhook_url/secret` | CE subscriber endpoint + shared HMAC secret |
| Keycloak federation | Keycloak host unreachable | `docker-compose.keycloak-pair.yml` up + realm import |
| WhatsApp Cloud API | `whatsapp_*` tokens unset | Meta Business app secret + phone_number_id + access_token |
| Traccar→Centrifugo | `traccar_api_token` / `centrifugo_api_url` | Traccar host + Centrifugo API key |
| PSP payments | Stripe/Paystack secret keys | Provider sandbox/live credentials |
| ERPNext doctypes | No bench | `bench --site … migrate` to install fixtures |
| Flutter/PWA | Build tooling | Flutter SDK + signing certs + HTTPS origin |
