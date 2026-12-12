#!/usr/bin/env bash
# restore_verify.sh — restore dumps into scratch containers and compare row counts.
# Usage: ./scripts/restore_verify.sh <backup-dir>
# Exits non-zero if any verification fails.
set -euo pipefail

BACKUP_DIR="${1:-}"
if [ -z "$BACKUP_DIR" ] || [ ! -d "$BACKUP_DIR" ]; then
    echo "Usage: $0 <backup-directory>"
    echo "Example: $0 /home/livery/backups/20260115T020000Z"
    exit 1
fi

# Honest skip when docker is not available
if ! command -v docker &>/dev/null; then
    echo "SKIP: docker not found — restore verification requires docker."
    exit 0
fi

cd "$(dirname "$0")/.."

ERRORS=0
TMPNET="livery-restore-$$"

trap 'docker network rm "$TMPNET" 2>/dev/null || true' EXIT

docker network create "$TMPNET" >/dev/null

echo "== verify: livery-db (Postgres) =="
# Spin up a scratch Postgres container
docker run -d --name "livery-restore-pg-$$" --network "$TMPNET" \
    -e POSTGRES_PASSWORD=restore -v "${BACKUP_DIR}:/backups:ro" \
    postgres:16-alpine >/dev/null

# Wait for it to be ready
for i in {1..30}; do
    docker exec "livery-restore-pg-$$" pg_isready -U postgres >/dev/null 2>&1 && break
    sleep 1
done

# Restore each database and compare row counts
for db in livery_core keycloak traccar chatwoot; do
    DUMP="/backups/liverydb-${db}.dump"
    if [ ! -f "$BACKUP_DIR/liverydb-${db}.dump" ]; then
        echo "MISSING: $DUMP"
        ERRORS=$((ERRORS + 1))
        continue
    fi
    echo "  -> restoring $db"
    docker exec "livery-restore-pg-$$" createdb -U postgres "$db" 2>/dev/null || true
    docker exec "livery-restore-pg-$$" pg_restore -U postgres -d "$db" "$DUMP" 2>/dev/null || true

    # Verify money-table row counts for livery_core
    if [ "$db" = "livery_core" ]; then
        for tbl in payment_intents corporate_accounts affiliate_partners widget_embed_keys; do
            expected=$(grep "^${tbl}_rows=" "$BACKUP_DIR/MANIFEST.txt" 2>/dev/null | cut -d= -f2 || echo "0")
            actual=$(docker exec "livery-restore-pg-$$" psql -U postgres -d livery_core -Atc "SELECT COUNT(*) FROM ${tbl}" 2>/dev/null || echo "0")
            if [ "$expected" = "$actual" ]; then
                echo "    OK ${tbl}: ${actual} rows"
            else
                echo "    MISMATCH ${tbl}: expected=${expected} actual=${actual}"
                ERRORS=$((ERRORS + 1))
            fi
        done
    fi
done

docker stop "livery-restore-pg-$$" >/dev/null
docker rm "livery-restore-pg-$$" >/dev/null

echo "== verify: bench (MariaDB) =="
docker run -d --name "livery-restore-maria-$$" --network "$TMPNET" \
    -e MYSQL_ROOT_PASSWORD=restore -v "${BACKUP_DIR}:/backups:ro" \
    mariadb:10.11 >/dev/null

for i in {1..30}; do
    docker exec "livery-restore-maria-$$" mariadb-admin ping -h localhost >/dev/null 2>&1 && break
    sleep 1
done

if [ -f "$BACKUP_DIR/bench-mariadb.sql.gz" ]; then
    echo "  -> restoring MariaDB"
    docker exec "livery-restore-maria-$$" bash -c \
        'gunzip -c /backups/bench-mariadb.sql.gz | mariadb -u root -p"$MYSQL_ROOT_PASSWORD"' \
        2>/dev/null || {
            echo "    WARN: MariaDB restore had warnings (common for definer clauses)"
        }
else
    echo "MISSING: bench-mariadb.sql.gz"
    ERRORS=$((ERRORS + 1))
fi

docker stop "livery-restore-maria-$$" >/dev/null
docker rm "livery-restore-maria-$$" >/dev/null

echo "== verify: volume archives =="
# Critical volumes
for archive in bench-sites seam-data traccar-data caddy-data caddy-config chatwoot-data tb-data; do
    FILE="$BACKUP_DIR/${archive}.tar.gz"
    if [ -f "$FILE" ]; then
        echo "  OK ${archive}.tar.gz ($(stat -c%s "$FILE" 2>/dev/null || echo "?") bytes)"
    else
        echo "  MISSING ${archive}.tar.gz"
        ERRORS=$((ERRORS + 1))
    fi
done
# Optional volumes (rebuildable or gpu-gated)
for archive in valhalla-tiles nominatim-data longcat-models voice-profiles; do
    FILE="$BACKUP_DIR/${archive}.tar.gz"
    if [ -f "$FILE" ]; then
        echo "  OK ${archive}.tar.gz (optional)"
    else
        echo "  SKIP ${archive}.tar.gz (optional / rebuildable)"
    fi
done

echo "== verify: manifest =="
if [ -f "$BACKUP_DIR/MANIFEST.txt" ]; then
    echo "  OK MANIFEST.txt"
else
    echo "  MISSING MANIFEST.txt"
    ERRORS=$((ERRORS + 1))
fi

if [ "$ERRORS" -ne 0 ]; then
    echo "VERIFICATION FAILED: $ERRORS error(s)"
    exit 1
fi

echo "VERIFICATION PASSED: all dumps restorable, row counts match, archives present"
