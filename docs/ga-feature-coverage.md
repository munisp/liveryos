# GA feature-coverage traceability matrix

GENERATED FILE — do not edit by hand. Regenerate with:
`python3 scripts/ga_feature_coverage.py` (source of truth:
`apps/livery_core/livery_core/review/coverage.py`).

Every GroundAlliance feature area maps to repo paths that are
verified to exist at generation time. If a feature loses all its
evidence (module deleted), it appears under **Uncovered** and the
test-suite goes red — the parity claim can never silently rot.

Coverage: **27/27** feature areas evidenced.

| GA feature area | GA reference | Evidence paths | Notes |
|---|---|---|---|
| Online reservations & booking widget | GA white-label booking widget / web reservations | `apps/booking_widget`<br>`apps/livery_core/livery_core/widget` | — |
| Corporate accounts & portal (PO policy, budgets, approvals) | GA corporate console / account billing | `apps/corporate_portal`<br>`apps/livery_core/livery_core/api/corporate_api.py`<br>`apps/livery_core/livery_core/widget/corporate.py` | — |
| Passenger app (PWA offline-first + native iOS/Android) | GA passenger app | `apps/passenger_pwa`<br>`apps/passenger_flutter`<br>`apps/livery_core/livery_core/api/passenger_api.py` | — |
| Driver/chauffeur app (PWA + native) | GA driver app | `apps/driver_pwa`<br>`apps/driver_flutter` | — |
| Dispatch console & assignment engine | GA dispatch grid / chauffeur assignment | `apps/livery_core/livery_core/dispatch/board.py` | — |
| Rate & pricing engine (zones, classes, time rules, promos) | GA rate manager / price quotes; parity gate ≥95% replay | `apps/livery_core/livery_core/rate_engine/engine.py`<br>`apps/livery_core/livery_core/rate_engine/promos.py` | parity_replay() harness is the cutover Gate-3 acceptance test |
| Flight tracking with auto-adjust + lock window | GA flight-aware pickup adjustment | `apps/livery_core/livery_core/adapters/flights/tracker.py` | — |
| Masked calling (rider↔chauffeur number privacy) | GA $30/mo masked-calling add-on — parity built-in | `apps/livery_core/livery_core/adapters/telephony/masking.py`<br>`apps/livery_core/livery_core/adapters/telephony/livekit_token.py` | — |
| Voice bots / after-hours concierge | GA answering-service workflows | `apps/livery_core/livery_core/adapters/telephony/pipecat_bot.py`<br>`services/longcat_tts_server.py` | bot discloses itself; never fakes a human |
| Notifications (WhatsApp/SMS/voice, market-aware) | GA passenger notifications | `apps/livery_core/livery_core/adapters/telephony/notify.py`<br>`apps/livery_core/livery_core/adapters/telephony/whatsapp.py` | NG = WhatsApp-first, PT = SMS-first; queued to outbox, never claimed sent |
| Payments: pre-auth/capture, EUR + NGN rails | GA payments (EBizCharge-parity posting + commission automation) | `apps/livery_core/livery_core/adapters/payments/gateway.py`<br>`apps/livery_core/livery_core/adapters/payments/intent.py`<br>`apps/livery_core/livery_core/adapters/payments/mbway.py`<br>`apps/livery_core/livery_core/adapters/payments/posting.py` | TigerBeetle ledger of record; integer minor units; currencies never blended |
| Instant chauffeur payout | GA driver payout workflows | `apps/livery_core/livery_core/api/instant_payout_api.py` | — |
| Affiliate network: farm-in/out, splits, GRES mapping, statements | GA GNet / affiliate farm-in-farm-out | `apps/livery_core/livery_core/affiliates/engine.py`<br>`apps/livery_core/livery_core/affiliates/gres.py`<br>`apps/livery_core/livery_core/affiliates/statements.py` | — |
| Invoicing & billing events | GA invoicing / billing | `apps/livery_core/livery_core/adapters/billing_events.py` | ERPNext CRM→Quotation→Sales Order→Sales Invoice→Payment Entry chain |
| Extras & upsell at booking | GA extras / meet-and-greet add-ons | `apps/livery_core/livery_core/dispatch/extras.py`<br>`apps/livery_core/livery_core/api/extras_api.py` | — |
| Lost & found | GA lost-and-found tracking | `apps/livery_core/livery_core/dispatch/lost_found.py`<br>`apps/livery_core/livery_core/api/lost_found_api.py` | — |
| Customer reviews & moderation | GA passenger feedback | `apps/livery_core/livery_core/review/queue.py`<br>`apps/review_console` | — |
| BI / management reports | GA reporting suite | `bi/dashboards`<br>`bi/sql` | Metabase read-replica only — never writes the OLTP path |
| KYC/KYB & chauffeur compliance | GA chauffeur/document compliance | `apps/livery_core/livery_core/kyc/engine.py`<br>`apps/livery_core/livery_core/kyc/kyb.py`<br>`apps/livery_core/livery_core/kyc/liveness.py`<br>`apps/livery_core/livery_core/kyc/docfraud.py` | engine provenance required on every result; unwired → manual review |
| Dual-market operation (PT EUR / NG NGN) | GA single-market operation — LiveryOS superset | `apps/livery_core/livery_core/funds`<br>`apps/livery_core/livery_core/onboarding` | one ledger per currency; cross-ledger postings structurally refused |
| GA transition bridge (CSV import / API gated) | GA itself — migration off GA | `apps/livery_core/livery_core/adapters/transition/ga_adapter.py`<br>`apps/livery_core/livery_core/migration` | ApiSource raises NotConfigured until Gate 1 delivers documented API |
| Public API, partner sync & lead intake | GA API / affiliate integrations | `apps/livery_core/livery_core/api/contract.py`<br>`apps/livery_core/livery_core/api/partner_sync_api.py`<br>`apps/livery_core/livery_core/api/partner_lead_api.py` | — |
| Search & availability | GA booking search | `apps/livery_core/livery_core/search/engine.py` | — |
| Service-area geo (zones, tracks) | GA service areas / geo-fencing | `apps/livery_core/livery_core/geo/zones.py`<br>`apps/livery_core/livery_core/geo/tracks.py` | — |
| Support inbox (Chatwoot omnichannel) | GA customer support tooling | `apps/livery_core/livery_core/api/chatwoot_api.py`<br>`apps/livery_core/livery_core/adapters/telephony/chatwoot.py` | — |
| Documents & statements | GA client documents / account statements | `apps/livery_core/livery_core/api/document_api.py`<br>`apps/livery_core/livery_core/api/statement_api.py` | — |
| Public pricing page | GA rate display for prospects | `apps/pricing_page` | — |

## Uncovered

None. Every GA feature area has existing evidence paths.
