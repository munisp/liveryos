# Chatwoot Unified Omnichannel Integration (Stage AX)

## Architecture

Chatwoot is the unified agent inbox layer that sits above the underlying
channel providers:

- **WhatsApp** — delivered via the existing Meta Cloud API adapter
  (`livery_core.adapters.telephony.whatsapp`) or Twilio sender;
  Chatwoot receives and sends through the same provider.
- **Email** — IMAP/SMTP inbox configured inside Chatwoot; corporate and
  invoice traffic is email-first for PT market.
- **SMS** — via Twilio or national aggregator; NG market falls back to SMS
  when WhatsApp is unavailable.
- **Future channels** (Telegram, Instagram, web widget) — added in the
  Chatwoot UI without code changes in LiveryOS.

```
Passenger / Corporate
       │
       ├─ WhatsApp ──► Meta Cloud API ──► Chatwoot inbox (whatsapp)
       ├─ Email ─────► SMTP/IMAP ───────► Chatwoot inbox (email)
       └─ SMS ───────► Twilio ──────────► Chatwoot inbox (sms)
                            │
                     Chatwoot agent UI
                            │
              livery_core.api.chatwoot_api.inbound
                            │
              Livery Event Outbox (support queue / comms records)
```

## Setup Steps

1. **Provision Chatwoot** via the compose service (`infra/docker-compose.yml`).
   The first boot requires a database migration and asset precompile:
   ```bash
   docker compose -f infra/docker-compose.yml run --rm chatwoot bundle exec rails db:chatwoot_prepare
   ```

2. **Create inboxes** through the Chatwoot web UI (port 3000 locally):
   - WhatsApp inbox → connect Meta WABA or Twilio
   - Email inbox → connect SMTP/IMAP credentials
   - SMS inbox → connect Twilio
   Note each inbox id (visible in URL `/app/accounts/{id}/settings/inboxes/{inbox_id}`).

3. **Configure webhooks** in Chatwoot:
   - Settings → Integrations → Webhooks → add endpoint:
     `https://bench.example.com/api/method/livery_core.api.chatwoot_api.inbound`
   - Optionally add a shared-secret token as a query parameter or custom
     header for verification.

4. **Set site config** in Frappe (Settings → LiveryOS):
   ```
   chatwoot_api_token     = <Chatwoot platform API token>
   chatwoot_webhook_secret = <shared secret>   (optional)
   ```

5. **Configure inbox mapping** in `livery_core` (per-tenant site config):
   ```json
   {
     "chatwoot_inbox_whatsapp": "1",
     "chatwoot_inbox_email": "2",
     "chatwoot_inbox_sms": "3"
   }
   ```

## Environment-Blocked Requirements

The following cannot be automated in compose and require operator action:

| Blocker | Why | Resolution |
|---|---|---|
| Chatwoot host public URL | Needs TLS domain + DNS | Caddy / reverse proxy |
| Chatwoot API token | Created per-account in UI | Settings → Profile → Access Tokens |
| Meta Business Account approval | Required for WhatsApp Business API | Meta Business Manager verification |
| SMTP/IMAP credentials | Email inbox needs real mailbox | Corporate mail admin |
| Twilio account (if used) | SMS / WhatsApp sender | Twilio console signup |
| `rails assets:precompile` | One-time Rails setup | CLI command above |
| Inbox setup | Channel-specific credentials | Chatwoot UI wizard per inbox |

## Tenancy Model

Every Chatwoot contact carries a `tenant` custom attribute. The adapter:

- Records `tenant` on every contact upsert and conversation create.
- Refuses cross-tenant contact lookup — a phone number belonging to tenant A
  cannot be overwritten by an upsert from tenant B.
- Conversations are scoped by inbox (one inbox per channel) and linked to
  the tenant-isolated contact.
- Webhook events normalised by `normalize_inbound` carry the tenant extracted
  from the contact's custom attributes.

This ensures that a multi-tenant deployment (e.g. `lisboa_prime` + `lagos_vip`)
cannot leak conversations across tenant boundaries.
