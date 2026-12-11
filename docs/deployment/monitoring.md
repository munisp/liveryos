# LiveryOS Monitoring & Alerting Runbook

> **Scope:** What to watch, where the health endpoints are, and which alerts page an operator.  
> **Start small:** A single-VPS deployment can begin with Uptime Kuma or a simple cron-based health checker; Prometheus/Grafana is the growth path.

---

## 1. Health endpoints (verified from compose + code)

| Service | Endpoint | Method | Expected | Notes |
|---------|----------|--------|----------|-------|
| **ERPNext bench** | `http://bench:8000/api/method/ping` | GET | `200 {"message":"pong"}` | Frappe built-in |
| **Partner API** | `http://partner-api:8090/api/ops/health` | GET | `200 {"status":"ok","uptime_s":…,"outbox":…}` | Exposes outbox stats (Phase AL) |
| **Keycloak** | `http://keycloak:8080/health/ready` | GET | `200 OK` | Quarkus smallrye-health |
| **Centrifugo** | `http://centrifugo:8000/health` | GET | `200` | Centrifugo built-in |
| **Traccar** | `http://traccar:8082/api/server` | GET | `200` | Traccar built-in (returns server info) |
| **Metabase** | `http://metabase:3000/api/health` | GET | `200 {"status":"ok"}` | Metabase built-in |
| **LiveKit** | `http://livekit:7880` | GET | `404` or websocket upgrade | No dedicated health path; check process |
| **Chatwoot** | `http://chatwoot:3000/api` | GET | `200` | Rails root |
| **MariaDB** | `mariadb-admin ping -h localhost` | CMD | `mysqld is alive` | Docker healthcheck already present |
| **livery-db (Postgres)** | `pg_isready -U postgres` | CMD | `0` exit | Docker healthcheck already present |
| **metabase-db (Postgres)** | `pg_isready -U postgres` | CMD | `0` exit | Docker healthcheck already present |
| **Redis** | `redis-cli ping` | CMD | `PONG` | No HTTP health endpoint |

**Honest gaps:**
- `valhalla`, `nominatim`, `longcat-tts` do not expose HTTP health endpoints. Monitor by container running state or proxy a trivial request.
- `livekit` has no `/health` — watch process uptime or port `7880` TCP connect.

---

## 2. Alert rules

### 2.1 Critical — page immediately

| Alert | Source / metric | Threshold | Action |
|-------|-----------------|-----------|--------|
| **Booking sync failure** | Partner API `/api/ops/health` returns non-200 OR `outbox.dead_letters` > 0 | Any dead letter | Check `/api/ops/outbox/dead-letters`; requeue or reconcile |
| **Outbox dead-letter depth** | `SELECT COUNT(*) FROM event_outbox WHERE dead_lettered_at IS NOT NULL` | > 0 for > 15 min | Investigate subscriber (CE webhook) health; check `livery_ce_webhook_url` / secret |
| **Webhook 4xx/5xx rate** | CE `/webhooks/liveryos/stats` — `ProjectionRefused` or `Rejected` rising | > 10 in 5 min | Check CE `partnerbridge` logs for `ErrProjectionConflict`; reconcile stream |
| **ErrProjectionConflict** | CE `partnerbridge` log line contains `ErrProjectionConflict` | Any occurrence | Human reconciliation required — streams are inconsistent |
| **Disk > 85%** | `df` on VPS | > 85% | Clean old backups, prune docker images, expand volume |
| **DB connection exhausted** | Postgres `pg_stat_activity` count near `max_connections` | > 80% | Check for connection leaks; restart app containers if needed |

### 2.2 Warning — Slack/email, page if sustained

| Alert | Source / metric | Threshold | Action |
|-------|-----------------|-----------|--------|
| **Payout batches stuck** | Not applicable to LiveryOS directly (payouts are CE-side). LiveryOS alert: `payment_intents` in `CREATED` > 48h | > 0 rows | Check PSP webhook delivery; verify `stripe_webhook_secret` |
| **Position ingest lag** | `position_fixes` latest `recorded_at` vs `now()` | > 5 min | Check Traccar webhook → bench connectivity |
| **Redis memory high** | `INFO memory` — `used_memory` vs max | > 80% | Restart redis (ephemeral-only; no data loss) |
| **Backup failed** | `scripts/backup.sh` exit code | non-zero | Check `/var/log/livery-backup.log`; disk space |
| **Certificate expiry** | Caddy / Let's Encrypt | < 7 days | Caddy auto-renews; alert means Caddy is down |

### 2.3 Info — dashboard only

| Metric | Source |
|--------|--------|
| Booking volume per tenant | `livery_core.event_outbox` group by tenant, type |
| GA import quarantine rate | `ga_import_rows` where status = `quarantined` |
| Affiliate partner health | `affiliate_partners` blocked routes count |
| JEV decision accuracy | `jev_decision_log` outcome_ok rate |

---

## 3. Suggested monitoring stack

### Single-VPS start (lightweight)

**Uptime Kuma** (Docker container):
- HTTP monitors for bench ping, partner-api health, keycloak ready, centrifugo health, traccar server, metabase health.
- TCP monitor for livekit:7880, redis:6379.
- Notification via Slack webhook or email.

**Logwatch cron** (daily):
```bash
#!/bin/bash
# /etc/cron.daily/livery-logwatch
docker compose -f /opt/liveryos/infra/docker-compose.yml logs --tail=1000 bench | grep -i "error\|fatal" | mail -s "LiveryOS daily error scan" ops@example.com
```

### Growth path (Prometheus + Grafana)

1. **Prometheus** scrapes:
   - `node_exporter` on the VPS (CPU, RAM, disk, network).
   - `postgres_exporter` sidecar on `livery-db`.
   - `mysqld_exporter` sidecar on `mariadb`.
   - `redis_exporter` sidecar on `redis`.
   - Blackbox exporter probing all HTTP health endpoints.

2. **Grafana dashboards:**
   - "LiveryOS Overview" — booking rate, outbox depth, position ingest lag, disk.
   - "DB Health" — connections, slow queries, replication lag (if read replica).
   - "Payments" — intent state breakdown, capture lag.

3. **Alertmanager** routes:
   - Critical → PagerDuty / phone.
   - Warning → Slack #ops-alerts.
   - Info → Grafana annotations only.

---

## 4. Log locations

| Component | Command to tail | Persistent? |
|-----------|-----------------|-------------|
| Bench / ERPNext | `docker compose logs -f bench` | Yes (json-file driver) |
| Partner API | `docker compose logs -f partner-api` | Yes |
| livery-db Postgres | `docker compose logs -f livery-db` | Yes |
| MariaDB | `docker compose logs -f mariadb` | Yes |
| Keycloak | `docker compose logs -f keycloak` | Yes |
| Traccar | `docker compose logs -f traccar` | Yes |
| Centrifugo | `docker compose logs -f centrifugo` | Yes |
| Chatwoot | `docker compose logs -f chatwoot` | Yes |
| Caddy access | `docker compose logs -f caddy` | Yes |
| Backup script | `/var/log/livery-backup.log` | Yes (rotate with logrotate) |

**Log rotation:** Configure `logrotate` for `/var/log/livery-backup.log` and set Docker log driver options:
```yaml
logging:
  driver: "json-file"
  options:
    max-size: "100m"
    max-file: "3"
```

---

## 5. Runbook quick-reference

| Symptom | Check | Fix |
|---------|-------|-----|
| Partner API 503 | `docker compose ps partner-api` | Restart container; check `LIVERYOS_DB_PATH` mount |
| Outbox not draining | `SELECT * FROM event_outbox WHERE published_at IS NULL` | Verify `livery_ce_webhook_url` / secret in site config; check CE `/webhooks/liveryos/stats` |
| Dead letters growing | `/api/ops/outbox/dead-letters` | Inspect `last_error`; requeue via `/api/ops/outbox/requeue` after root cause fixed |
| CE returns 422 on webhook | CE logs for `ErrProjectionConflict` | Reconcile booking/trip state manually; do NOT retry blindly |
| Traccar positions stale | Traccar web UI + `position_fixes` table | Check device protocol port; verify webhook URL in `traccar.xml` |
| Keycloak login fails | `docker compose logs keycloak` | Check `KC_DB_URL` connectivity to `livery-db`; realm JSON valid? |
| Disk full | `df -h` | `docker system prune -a`; expand volume; reduce backup retention |

---

## 6. Metric / event name reference (verified from code)

These strings appear in source code and are referenced by alert rules above:

- `event_outbox` — table name (`infra/postgres-init.sql`)
- `dead_lettered_at` — column name (`infra/postgres-init.sql`, `apps/livery_core/adapters/outbox.py`)
- `ErrProjectionConflict` — Go error variable (`concierge-engine/services/core-api/internal/partnerbridge/projector.go`)
- `outbox.dead_letters` — partner-api health response key (`apps/livery_core/bridge/partner_http.py`)
- `payment_intents` — table name (`infra/postgres-init.sql`)
- `position_fixes` — table name (`infra/postgres-init.sql`)
