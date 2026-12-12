#!/usr/bin/env bash
# Project-scoped backup for the transport-sahayak stack. Touches only this
# project's containers; databases are dumped online (no downtime).
#   deploy/scripts/backup.sh [target-dir]   (default: ../transport-sahayak-backups/<UTC timestamp>)
# For the scheduled, encrypted, retention-limited job use backup-daily.sh.
# Produces (mode 0600, PLAINTEXT — encrypt or delete after copying off-server):
#   app-db.dump        pg_dump -Fc of the application DB (accounts, reports, analytics)
#   signals-db.dump    pg_dump -Fc of the Signals DPG DB (incidents, registry, actions, identities)
#   signals-redis.rdb  Redis snapshot (ingest stream; reconstructible, kept for completeness)
#   secrets.tar.gz     ~/.config/transport-sahayak (generated secrets + DPG keys)
#   MANIFEST           git commit, image ids, sizes, sha256 sums
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
SECRETS_DIR="${TS_SECRETS_DIR:-$HOME/.config/transport-sahayak}"
DEST="${1:-$(cd "$REPO/.." && pwd)/transport-sahayak-backups/$(date -u +%Y%m%dT%H%M%SZ)}"
umask 077
mkdir -p "$DEST"
SUDO=""; docker info >/dev/null 2>&1 || SUDO="sudo -n"

echo "[backup] → $DEST"
$SUDO docker exec ts-app-db pg_dump -U transport_sahayak -d transport_sahayak -Fc > "$DEST/app-db.dump"
$SUDO docker exec ts-signals-db pg_dump -U signals -d signals -Fc > "$DEST/signals-db.dump"
$SUDO docker exec ts-signals-redis sh -c 'redis-cli -a "$REDIS_PASSWORD" --no-auth-warning --rdb /tmp/dump.rdb >/dev/null && cat /tmp/dump.rdb && rm -f /tmp/dump.rdb' > "$DEST/signals-redis.rdb" || echo "[backup] redis snapshot skipped"
# backup.key (the archive-encryption key) is deliberately excluded: it must be
# kept OFF this server, never inside the archives it unlocks.
tar -C "$(dirname "$SECRETS_DIR")" --exclude=backup.key --exclude=".bootstrap.*" -czf "$DEST/secrets.tar.gz" "$(basename "$SECRETS_DIR")"
{
  echo "created_utc=$(date -u +%FT%TZ)"
  echo "git_commit=$(git -C "$REPO" rev-parse HEAD 2>/dev/null || echo unknown)"
  for c in ts-web ts-backend ts-signals-api; do echo "image_$c=$($SUDO docker inspect -f '{{.Image}}' "$c" 2>/dev/null || echo none)"; done
  (cd "$DEST" && sha256sum app-db.dump signals-db.dump signals-redis.rdb secrets.tar.gz 2>/dev/null)
} > "$DEST/MANIFEST"
ls -la "$DEST"
echo "[backup] done. Store a copy OFF this server (contains secrets + personal data)."
