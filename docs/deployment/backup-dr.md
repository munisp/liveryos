# LiveryOS Backup & Disaster-Recovery Runbook

> **Scope:** Platform state, satellite data, and configuration needed to rebuild a single-VPS LiveryOS stack from bare metal to "accepting bookings".
> **Owner:** Platform ops. Review quarterly.
> **RTO target:** 4 hours. **RPO target:** 24 hours (nightly logical dumps).

---

## 1. What state exists

| Service | Store | Volatile? | Backup method | Volume / path (compose) |
|---------|-------|-----------|---------------|------------------------|
| **ERPNext bench** | MariaDB (`mariadb`) | No | `mariadb-dump` logical | `mariadb-data` |
| **LiveryOS platform DB** | Postgres (`livery-db`) — `livery_core` | No | `pg_dump -Fc` logical + WAL-E if configured | `livery-pg-data` |
| **Keycloak SSO** | Postgres (`livery-db`) — `keycloak` | No | `pg_dump -Fc` + realm JSON export | `livery-pg-data` |
| **Traccar GPS** | Postgres (`livery-db`) — `traccar` | No | `pg_dump -Fc` | `livery-pg-data` |
| **Chatwoot** | Postgres (`livery-db`) — `chatwoot` | No | `pg_dump -Fc` | `livery-pg-data` |
| **Metabase** | Postgres (`metabase-db`) | No | `pg_dump -Fc` | `metabase-db-data` |
| **Redis** | In-memory + AOF (optional) | **Yes** | Ephemeral-only by design | `redis-data` |
| **TigerBeetle ledger** | TigerBeetle data file (`0_0.tigerbeetle`) | **No** | `tar` of volume **with the tigerbeetle service stopped** (the data file must be quiescent — a live copy can be inconsistent); ledger of record, losing it means rebuilding balances from Postgres projections + reconciliation | `tb-data` |
| **Bench sites / private files** | Frappe sites dir | No | `tar` of volume | `bench-sites` |
| **Partner seam (SQLite)** | `seam.db` (quotes, bookings, idem, outbox) | No | `cp` of file | `seam-data` |
| **Traccar config** | XML + props | No | `tar` of volume | `traccar-data` |
| **Valhalla tiles** | OSM routing graph | Rebuildable | `tar` (large; optional) | `valhalla-tiles` |
| **Nominatim** | OSM geocoding DB | Rebuildable | `tar` (very large; optional) | `nominatim-data` |
| **Keycloak realms** | Realm JSON definitions | No | Export + version-control | `./keycloak/` (bind-mount) |
| **Caddy TLS** | Certificates + config | Re-obtainable | `tar` of volumes | `caddy-data`, `caddy-config` |
| **Centrifugo** | Config JSON only | No | Version-controlled | `./centrifugo.json` (bind-mount) |
| **LiveKit** | Config YAML only | No | Version-controlled | `./livekit.yaml` (bind-mount) |

**Honest gaps:**
- `redis-data` is ephemeral-only (cache/queue). A restart loses in-flight jobs; the design accepts this (idempotency keys + outbox replay recover).
- `longcat-models` and `voice-profiles` are GPU-gated; on GPU-less hosts these services simply do not exist (`profiles: ["gpu"]`).

---

## 2. Backup schedule

### Nightly (02:00 UTC)
Run `scripts/backup.sh` from the repo root via cron:

```cron
0 2 * * * cd /opt/liveryos && ./scripts/backup.sh >> /var/log/livery-backup.log 2>&1
```

What the script captures each night:
1. **Postgres logical dumps** (`pg_dump -Fc`) for `livery_core`, `keycloak`, `traccar`, `chatwoot` from `livery-db`.
2. **MariaDB logical dump** (`mariadb-dump --all-databases`) from `mariadb`.
3. **Metabase DB** (`pg_dump -Fc`) from `metabase-db`.
4. **Keycloak realm export** — `bin/kc.sh export` for both `liveryos` and `master` realms.
5. **Volume tarballs:** `bench-sites`, `seam-data`, `traccar-data`, `caddy-data`, `caddy-config`.
6. **Row-count manifest** for money tables (`payment_intents`, `corporate_accounts`, `affiliate_partners`, `widget_embed_keys`) — verified restorable.
7. **SHA-256 manifest** of every artifact.

### WAL archiving (env-gated)
If `WAL_GS_BUCKET` is set, `archive_command` pushes WAL segments to GCS/S3 for point-in-time recovery (PITR). Without it, RPO is 24 hours (last nightly dump).

### Monthly archive
On the 1st of each month, the nightly script tags the dump as `monthly/` and retention extends to 12 months.

---

## 3. Retention

| Tier | Frequency | Retention | Storage |
|------|-----------|-----------|---------|
| Daily | Every night | 30 days | Local + offsite (`RCLONE_REMOTE`) |
| Monthly | 1st of month | 12 months | Offsite only |
| WAL | Continuous | 7 days | Object storage (env-gated) |

Pruning is automatic: `scripts/backup.sh` runs `find … -mtime +${KEEP_DAYS} -exec rm -rf {} +`.

---

## 4. Restore procedure

### 4.1 Pre-requisites
- Target host with Docker + Compose plugin installed.
- `.env` file populated (`DB_ROOT_PASSWORD`, `PG_PASSWORD`, etc.).
- Backup tarball or directory available at `RESTORE_DIR`.

### 4.2 Full stack rebuild (single-VPS loss)

```bash
# 1. Clone / checkout the same git revision recorded in MANIFEST.txt
git checkout <revision-from-manifest>

# 2. Bootstrap empty infra
docker compose -f infra/docker-compose.yml -f infra/docker-compose.prod.yml up -d mariadb livery-db redis metabase-db

# 3. Restore MariaDB (ERPNext)
docker compose -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
  exec -T mariadb mariadb -u root -p"$DB_ROOT_PASSWORD" \
  < <(gunzip -c "$RESTORE_DIR/bench-mariadb.sql.gz")

# 4. Restore Postgres databases
docker compose -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
  exec -T livery-db pg_restore -U postgres -d livery_core --clean --if-exists \
  < "$RESTORE_DIR/liverydb-livery_core.dump"
# Repeat for keycloak, traccar, chatwoot

# 5. Restore Metabase DB
docker compose -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
  exec -T metabase-db pg_restore -U postgres -d postgres --clean --if-exists \
  < "$RESTORE_DIR/metabase-db.dump"

# 6. Restore volumes
docker run --rm -v liveryos_bench-sites:/sites -v "$RESTORE_DIR":/in alpine \
  tar xzf /in/bench-sites.tar.gz -C /sites
docker run --rm -v liveryos_seam-data:/seam -v "$RESTORE_DIR":/in alpine \
  tar xzf /in/seam-data.tar.gz -C /seam
docker run --rm -v liveryos_traccar-data:/opt/traccar/conf -v "$RESTORE_DIR":/in alpine \
  tar xzf /in/traccar-data.tar.gz -C /opt/traccar/conf

# 7. Keycloak realm import (idempotent — existing realms are untouched)
# The compose bind-mount at ./keycloak:/opt/keycloak/data/import:ro handles this on boot.
# If realms diverged from version control, also import the nightly JSON export:
docker compose -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
  exec keycloak /opt/keycloak/bin/kc.sh import --file /opt/keycloak/data/import/realm-liveryos.json

# 8. Start remaining services
docker compose -f infra/docker-compose.yml -f infra/docker-compose.prod.yml up -d

# 9. Verify
curl -sf https://bench.example.com/api/method/ping || echo "ERPNext not ready"
curl -sf http://localhost:8090/api/ops/health || echo "Partner API not ready"
```

### 4.3 Partial restore (single database corruption)
Follow steps 2–4 for the affected database only; leave other services running.

### 4.4 Seam-only restore (partner state loss)
If `seam.db` is corrupted but Postgres is healthy:
```bash
docker compose stop partner-api
docker run --rm -v liveryos_seam-data:/seam -v "$RESTORE_DIR":/in alpine \
  cp /in/seam.db /seam/seam.db
docker compose start partner-api
```

---

## 5. DR runbook — single VPS total loss

**Scenario:** The VPS is unrecoverable (disk failure, provider outage, compromise).

| Step | Action | ETA |
|------|--------|-----|
| 0 | PagerDuty / Slack alert fired by uptime monitor | 0 min |
| 1 | Provision replacement VPS (same spec: 4 vCPU, 16 GB, 200 GB SSD) | 15 min |
| 2 | Install Docker, docker-compose-plugin, git, rclone | 20 min |
| 3 | `git clone` repo, checkout revision from latest MANIFEST | 5 min |
| 4 | Copy `.env` from 1Password / Bitwarden (never stored in repo) | 5 min |
| 5 | Pull latest nightly backup from offsite (`rclone copy`) | 30 min |
| 6 | Execute §4.2 restore procedure | 60 min |
| 7 | DNS cutover to new IP | 5 min |
| 8 | Smoke tests: booking widget quote → booking → assign | 15 min |
| 9 | Post-incident review scheduled within 24 h | — |

**RTO target:** 4 hours (steps 1–8).  
**RPO target:** 24 hours without WAL; 5 minutes with WAL archiving (env-gated).

---

## 6. Quarterly restore drill

**Cadence:** First Monday of each quarter at 09:00 UTC.

**Drill script:**
1. Spin up an isolated throwaway VPS or local VM.
2. Pick a random nightly backup from the past 30 days.
3. Perform full restore per §4.2.
4. Run `scripts/restore_verify.sh` — compares row counts in restored scratch containers against the manifest.
5. Run smoke tests: `curl` health endpoints, create a test booking via partner API.
6. Document pass/fail in `ops/drills/YYYY-QN.md`.
7. **Fail criteria:** Any non-zero exit from `restore_verify.sh`, any health endpoint returning non-200, or any missing service/volume from the backup.

**Escalation:** If the drill fails, open a P1 ticket and freeze production deploys until root cause is fixed.

---

## 7. Env-gated features (honest)

| Feature | Environment variable | Without it |
|---------|---------------------|------------|
| Offsite backup | `RCLONE_REMOTE` | Local disk only |
| WAL archiving / PITR | `WAL_GS_BUCKET` | RPO = 24 h (nightly dump) |
| GPU voice synthesis | `COMPOSE_PROFILES=gpu` | `longcat-tts` absent; voice degrades to piper |
| Keycloak production mode | `KEYCLOAK_ADMIN`, `KC_ADMIN_PASSWORD` | Dev mode (not for prod) |

---

## 8. Service & volume name reference

**Services** (from `infra/docker-compose.yml` + `infra/docker-compose.prod.yml`):
`mariadb`, `livery-db`, `redis`, `bench`, `valhalla`, `nominatim`, `traccar`, `centrifugo`, `keycloak`, `partner-api`, `chatwoot`, `livekit`, `longcat-tts` (gpu profile), `metabase`, `metabase-db`, `caddy`

**Volumes**:
`mariadb-data`, `seam-data`, `livery-pg-data`, `redis-data`, `tb-data`, `bench-sites`, `valhalla-tiles`, `nominatim-data`, `traccar-data`, `metabase-db-data`, `longcat-models`, `voice-profiles`, `chatwoot-data`, `caddy-data`, `caddy-config`

**Databases in `livery-db`**:
`livery_core`, `keycloak`, `traccar`, `chatwoot`
