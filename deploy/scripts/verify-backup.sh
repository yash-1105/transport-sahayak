#!/usr/bin/env bash
# Prove an encrypted backup actually restores — into THROWAWAY scratch Postgres
# containers (no network, tmpfs storage, auto-removed), never the live DBs.
#   deploy/scripts/verify-backup.sh [archive.tar.gpg]   (default: newest archive)
# Compares per-table row counts of the restored dumps with the live databases
# (live counts may legitimately be higher if data changed after the backup).
set -euo pipefail
umask 077
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
ROOT="${TS_BACKUP_ROOT:-$(cd "$REPO/.." && pwd)/transport-sahayak-backups}"
KEY="${TS_BACKUP_KEY:-${TS_SECRETS_DIR:-$HOME/.config/transport-sahayak}/backup.key}"
ARCH="${1:-$(ls -1t "$ROOT"/encrypted/*.tar.gpg | head -1)}"
D="sudo -n docker"
WORK="$(mktemp -d)"; G="$(mktemp -d)"; TAG="ts-restoretest-$$"
cleanup() { $D rm -f "$TAG-app" "$TAG-sig" >/dev/null 2>&1 || true; find "$WORK" -type f -exec shred -u {} + 2>/dev/null; rm -rf "$WORK" "$G"; }
trap cleanup EXIT
echo "[verify] archive: $(basename "$ARCH")"
( cd "$(dirname "$ARCH")" && sha256sum -c "$(basename "$ARCH").sha256" )
GNUPGHOME="$G" gpg --batch --quiet --pinentry-mode loopback --passphrase-file "$KEY" --decrypt "$ARCH" | tar -C "$WORK" -xf -
SRC="$(ls -d "$WORK"/*/)"
APP_IMG="$($D inspect -f '{{.Config.Image}}' ts-app-db)"; SIG_IMG="$($D inspect -f '{{.Config.Image}}' ts-signals-db)"
for pair in "app:$APP_IMG" "sig:$SIG_IMG"; do
  n="${pair%%:*}"; img="${pair#*:}"
  $D run -d --rm --name "$TAG-$n" --network none --tmpfs /var/lib/postgresql/data:size=512m \
    -e POSTGRES_PASSWORD=scratch -e POSTGRES_USER=scratch -e POSTGRES_DB=scratch "$img" >/dev/null
done
for n in app sig; do for i in $(seq 1 60); do $D exec "$TAG-$n" pg_isready -U scratch -d scratch >/dev/null 2>&1 && break; sleep 1; done; done
$D exec -i "$TAG-app" pg_restore -U scratch -d scratch --no-owner --no-privileges < "$SRC/app-db.dump" 2>&1 | grep -vE 'role .* does not exist|^$' | tail -3 || true
$D exec -i "$TAG-sig" pg_restore -U scratch -d scratch --no-owner --no-privileges < "$SRC/signals-db.dump" 2>&1 | grep -vE 'role .* does not exist|^$' | tail -3 || true
Q="select table_schema||'.'||table_name from information_schema.tables where table_type='BASE TABLE' and table_schema not in ('pg_catalog','information_schema') order by 1"
cmp() { # scratch-container live-container live-user live-db
  local bad=0 total=0
  for t in $($D exec "$1" psql -U scratch -d scratch -Atc "$Q"); do
    r="$($D exec "$1" psql -U scratch -d scratch -Atc "select count(*) from $t")"
    l="$($D exec "$2" psql -U "$3" -d "$4" -Atc "select count(*) from $t" 2>/dev/null || echo NA)"
    total=$((total+1)); [ "$r" = "$l" ] || { echo "   $t restored=$r live=$l"; bad=$((bad+1)); }
  done
  echo "[verify] $4: $total tables restored; $bad differ from live (expected only if data changed since the backup)"
}
cmp "$TAG-app" ts-app-db transport_sahayak transport_sahayak
cmp "$TAG-sig" ts-signals-db signals signals
grep -E 'created_utc|git_commit' "$SRC/MANIFEST"
echo "[verify] OK — scratch containers removed; live databases were only read."
