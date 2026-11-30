#!/bin/sh
set -eu

cd "$(dirname "$0")/.."
if [ -z "${HAATLY_BACKUP_PASSPHRASE:-}" ] && [ -f .env ]; then
    HAATLY_BACKUP_PASSPHRASE="$(sed -n 's/^HAATLY_BACKUP_PASSPHRASE=//p' .env)"
fi
export HAATLY_BACKUP_PASSPHRASE
: "${HAATLY_BACKUP_PASSPHRASE:?set HAATLY_BACKUP_PASSPHRASE}"
PROD="docker compose -f compose.prod.yaml --env-file .env"
DRILL="docker compose -p haatly-drill -f compose.prod.yaml --env-file .env"
WORK="$(mktemp -d)"
STARTED="$(date +%s)"

decrypt() {
    openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass env:HAATLY_BACKUP_PASSPHRASE
}

fetch() {
    key="$($PROD run --rm -T --no-deps api haatly-objects latest "$1" | tr -d '\r')"
    echo "restoring $key" >&2
    $PROD run --rm -T --no-deps api haatly-objects get "$key" | decrypt
}

fetch postgres/ > "$WORK/haatly.dump"
fetch tigerbeetle/ > "$WORK/tigerbeetle.tar"

$DRILL down --volumes --remove-orphans >/dev/null 2>&1 || true
docker volume create haatly-drill_tigerbeetle-data >/dev/null
docker run --rm -i -v haatly-drill_tigerbeetle-data:/data alpine:3.20 tar -C /data -xf - < "$WORK/tigerbeetle.tar"
HAATLY_ARCHIVE_MODE=off $DRILL up -d --wait postgres
$DRILL exec -T postgres pg_restore --clean --if-exists --no-owner -U postgres -d haatly < "$WORK/haatly.dump"
HAATLY_ARCHIVE_MODE=off $DRILL up -d --wait --no-deps tigerbeetle
HAATLY_ARCHIVE_MODE=off $DRILL run --rm --no-deps -T api python -c "
import asyncio
from haatly.ledger.public import LedgerSettings, open_tigerbeetle
async def main():
    async with open_tigerbeetle(LedgerSettings()) as gateway:
        assert await gateway.is_reachable()
    print('ledger answers')
asyncio.run(main())
"
COUNTS="$($DRILL exec -T postgres psql -U postgres -d haatly -At -c "SELECT (SELECT count(*) FROM identity.users) || ' users, ' || (SELECT count(*) FROM ordering.orders) || ' orders, ' || (SELECT count(*) FROM catalog.products) || ' products'")"
$DRILL down --volumes --remove-orphans >/dev/null
rm -rf "$WORK"
echo "restore drill: ${COUNTS}; ledger answered; took $(( $(date +%s) - STARTED )) s"
