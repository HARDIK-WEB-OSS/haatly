#!/bin/sh
set -eu

cd "$(dirname "$0")/.."
if [ -z "${HAATLY_BACKUP_PASSPHRASE:-}" ] && [ -f .env ]; then
    HAATLY_BACKUP_PASSPHRASE="$(sed -n 's/^HAATLY_BACKUP_PASSPHRASE=//p' .env)"
fi
export HAATLY_BACKUP_PASSPHRASE
: "${HAATLY_BACKUP_PASSPHRASE:?set HAATLY_BACKUP_PASSPHRASE in .env}"
COMPOSE="docker compose -f compose.prod.yaml --env-file .env"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
KEEP="${HAATLY_BACKUP_KEEP:-30}"

encrypt() {
    openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt -pass env:HAATLY_BACKUP_PASSPHRASE
}

upload() {
    $COMPOSE run --rm -T --no-deps api haatly-objects put "$1"
}

$COMPOSE exec -T postgres pg_dump --format=custom --no-owner -U postgres haatly | encrypt | upload "postgres/${STAMP}.dump.enc"

$COMPOSE stop api worker tigerbeetle
trap '$COMPOSE start tigerbeetle api worker' EXIT
docker run --rm -v haatly-prod_tigerbeetle-data:/data:ro alpine:3.20 tar -C /data -cf - . | encrypt | upload "tigerbeetle/${STAMP}.tar.enc"
$COMPOSE start tigerbeetle api worker
trap - EXIT

$COMPOSE run --rm -T --no-deps api haatly-objects prune postgres/ "$KEEP"
$COMPOSE run --rm -T --no-deps api haatly-objects prune tigerbeetle/ "$KEEP"
echo "backup ${STAMP} uploaded"
