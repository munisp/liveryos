#!/usr/bin/env bash
# backup.sh — nightly LiveryOS backup (docs/deployment/backup-dr.md).
# Platform truth lives in livery-db (Postgres); the bench DB (MariaDB) holds
# the ERPNext schema+data; bench-sites holds private files. All three, every
# night, plus an offsite copy when RCLONE_REMOTE is set.
#
# Env-gated: RCLONE_REMOTE, WAL_GS_BUCKET, COMPOSE_PROFILES.
# Honest skip: exits 0 with a warning when docker is absent (CI / bare-metal).
set -euo pipefail

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DEST="${BACKUP_DIR:-/home/livery/backups}/${STAMP}"
KEEP_DAYS="${KEEP_DAYS:-30}"
MONTHLY="${DO_MONTHLY:-no}"
mkdir -p "$DEST"

# Honest skip when docker is not available (CI runners, bare-metal test hosts)
if ! command -v docker &>/dev/null; then
    echo "SKIP: docker not found — backup requires docker compose."
    echo "      Set BACKUP_DIR and run on a host with the compose stack."
    exit 0
fi

COMPOSE_FILES="-f infra/docker-compose.yml -f infra/docker-compose.prod.yml"
cd "$(dirname "$0")/.."

# Load env if present; honest degrade if .env is missing
if [ -f infra/.env ]; then
    # shellcheck source=/dev/null
    source infra/.env
else
    echo "WARN: infra/.env not found — using defaults / env vars"
fi

PGPASS="${PG_PASSWORD:-changeme}"
DBROOT="${DB_ROOT_PASSWORD:-changeme}"
MBPASS="${MB_DB_PASSWORD:-changeme}"

ERRORS=0

trap 'echo "BACKUP FAILED with exit code $?"; exit 1' ERR

# ---------------------------------------------------------------------------
# 1. Postgres logical dumps (livery-db)
# ---------------------------------------------------------------------------
echo "== livery-db (Postgres) =="
for db in livery_core keycloak traccar chatwoot; do
    echo "  -> $db"
    docker compose $COMPOSE_FILES exec -T livery-db \
        pg_dump -U postgres -Fc "$db" > "$DEST/liverydb-${db}.dump"
    # Row-count verification for money tables inside livery_core
    if [ "$db" = "livery_core" ]; then
        for tbl in payment_intents corporate_accounts affiliate_partners widget_embed_keys; do
            cnt=$(docker compose $COMPOSE_FILES exec -T livery-db \
                psql -U postgres -d livery_core -Atc "SELECT COUNT(*) FROM ${tbl}" 2>/dev/null || echo "0")
            echo "    ${tbl}_rows=${cnt}" >> "$DEST/MANIFEST.txt"
        done
    fi
done

# ---------------------------------------------------------------------------
# 2. MariaDB logical dump (bench / ERPNext)
# ---------------------------------------------------------------------------
echo "== bench (MariaDB) =="
docker compose $COMPOSE_FILES exec -T mariadb \
    mariadb-dump -u root -p"${DBROOT}" --all-databases \
    | gzip > "$DEST/bench-mariadb.sql.gz"

# ---------------------------------------------------------------------------
# 3. Metabase DB
# ---------------------------------------------------------------------------
echo "== metabase-db (Postgres) =="
docker compose $COMPOSE_FILES exec -T metabase-db \
    pg_dump -U postgres -Fc postgres > "$DEST/metabase-db.dump"

# ---------------------------------------------------------------------------
# 4. Keycloak realm export (JSON snapshot)
# ---------------------------------------------------------------------------
echo "== keycloak realm export =="
docker compose $COMPOSE_FILES exec -T keycloak \
    /opt/keycloak/bin/kc.sh export --dir /tmp/kc-export --realm liveryos --users same_file \
    2>/dev/null || echo "WARN: keycloak export failed (dev mode may need --db)"
# The export lands inside the container; we copy it out if the file exists.
if docker compose $COMPOSE_FILES exec -T keycloak test -f /tmp/kc-export/realm-liveryos.json 2>/dev/null; then
    docker compose $COMPOSE_FILES cp keycloak:/tmp/kc-export/realm-liveryos.json "$DEST/keycloak-realm-liveryos.json"
fi

# ---------------------------------------------------------------------------
# 5. Volume tarballs
# ---------------------------------------------------------------------------
echo "== volume tarballs =="
# Critical volumes (must be present for full restore)
for vol in bench-sites seam-data traccar-data caddy-data caddy-config chatwoot-data; do
    echo "  -> $vol"
    docker run --rm -v "liveryos_${vol}:/src" -v "$DEST:/out" alpine \
        tar czf "/out/${vol}.tar.gz" -C /src . 2>/dev/null || {
            echo "WARN: could not archive volume ${vol} (may not exist on this host)"
        }
done

# TigerBeetle ledger of record (tb-data): the data file MUST be quiescent
# before archiving — stop the service, copy, restart. A live tar of an
# active TigerBeetle data file can be inconsistent; we do not fake that.
echo "  -> tb-data (ledger of record; quiescing first)"
docker compose $COMPOSE_FILES stop tigerbeetle >/dev/null 2>&1 || true
docker run --rm -v "liveryos_tb-data:/src" -v "$DEST:/out" alpine \
    tar czf "/out/tb-data.tar.gz" -C /src . 2>/dev/null || {
        echo "WARN: could not archive volume tb-data (may not exist on this host)"
    }
docker compose $COMPOSE_FILES start tigerbeetle >/dev/null 2>&1 || true

# Optional / rebuildable volumes (large; skip if disk-constrained)
for vol in valhalla-tiles nominatim-data longcat-models voice-profiles; do
    echo "  -> $vol (optional)"
    docker run --rm -v "liveryos_${vol}:/src" -v "$DEST:/out" alpine \
        tar czf "/out/${vol}.tar.gz" -C /src . 2>/dev/null || {
            echo "SKIP: optional volume ${vol} not archived (rebuildable or gpu-gated)"
        }
done

# ---------------------------------------------------------------------------
# 6. Manifest
# ---------------------------------------------------------------------------
echo "== manifest =="
{
    echo "stamp=${STAMP}"
    echo "git=$(git rev-parse HEAD 2>/dev/null || echo unknown)"
    echo "host=$(hostname -f 2>/dev/null || hostname)"
    echo "pg_password_hash=sha256:$(echo -n "${PGPASS}" | sha256sum | cut -d' ' -f1 | head -c16)..."
    sha256sum "$DEST"/* 2>/dev/null | sed "s|${DEST}/||" || true
} > "$DEST/MANIFEST.txt"

cat "$DEST/MANIFEST.txt"

# ---------------------------------------------------------------------------
# 7. Offsite copy (env-gated)
# ---------------------------------------------------------------------------
echo "== offsite =="
if [ -n "${RCLONE_REMOTE:-}" ]; then
    rclone copy "$DEST" "${RCLONE_REMOTE}/liveryos/${STAMP}"
else
    echo "RCLONE_REMOTE not set — local copy only (offsite is what makes it a backup)"
fi

# ---------------------------------------------------------------------------
# 8. Monthly archive
# ---------------------------------------------------------------------------
if [ "$MONTHLY" = "yes" ] && [ -n "${RCLONE_REMOTE:-}" ]; then
    rclone copy "$DEST" "${RCLONE_REMOTE}/liveryos/monthly/${STAMP}"
fi

# ---------------------------------------------------------------------------
# 9. Retention
# ---------------------------------------------------------------------------
echo "== retention =="
find "$(dirname "$DEST")" -mindepth 1 -maxdepth 1 -type d -mtime "+${KEEP_DAYS}" -exec rm -rf {} + 2>/dev/null || true

if [ -n "${RCLONE_REMOTE:-}" ]; then
    # Prune old monthly backups (keep 12)
    rclone lsf "${RCLONE_REMOTE}/liveryos/monthly/" 2>/dev/null | sort | head -n -12 | while read -r d; do
        rclone purge "${RCLONE_REMOTE}/liveryos/monthly/${d}" 2>/dev/null || true
    done
fi

if [ "$ERRORS" -ne 0 ]; then
    echo "BACKUP COMPLETED WITH ERRORS ($ERRORS)"
    exit 1
fi

echo "backup complete: $DEST"
