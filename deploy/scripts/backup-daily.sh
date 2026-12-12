#!/usr/bin/env bash
# Scheduled, ENCRYPTED, retention-limited backup for the transport-sahayak stack.
# Run by claudeuser's crontab (see SELF_HOSTED_DEPLOYMENT.md → "Backups"):
#   17 2 * * *  /home/claudeuser/Yash/transport-sahayak/deploy/scripts/backup-daily.sh
#
# 1. Disk preflight — refuses to run unless the filesystem keeps a large reserve
#    for the other workloads on this shared server (MIN_FREE_GB, default 25 GB)
#    AND has room for MULTIPLIER × the last archive (peak = plaintext staging +
#    encrypted output).
# 2. Runs backup.sh (online pg_dump of app + Signals DBs, Redis snapshot, secrets)
#    into a private 0700 staging dir.
# 3. Encrypts everything into ONE file with GnuPG symmetric AES-256 (with
#    integrity check) using the key in ~/.config/transport-sahayak/backup.key,
#    then shreds the plaintext staging dir. Plaintext never outlives the run.
# 4. Retention: keeps the newest KEEP archives (default 14) and never lets the
#    encrypted archives exceed MAX_TOTAL_MB (default 2048 MB).
# 5. Reports: appends to backup.log, writes LAST_STATUS (OK|FAIL + time + reason)
#    and logs to syslog (tag transport-sahayak-backup). Non-zero exit on failure.
#
# The key is created on first run (0600). WITHOUT IT THE ARCHIVES CANNOT BE
# DECRYPTED — store a copy off this server (password manager). Never commit it.
set -euo pipefail
umask 077
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
ROOT="${TS_BACKUP_ROOT:-$(cd "$REPO/.." && pwd)/transport-sahayak-backups}"
SECRETS_DIR="${TS_SECRETS_DIR:-$HOME/.config/transport-sahayak}"
KEY="${TS_BACKUP_KEY:-$SECRETS_DIR/backup.key}"
KEEP="${KEEP:-14}"
MAX_TOTAL_MB="${MAX_TOTAL_MB:-2048}"
MIN_FREE_GB="${MIN_FREE_GB:-25}"
MULTIPLIER="${MULTIPLIER:-4}"
ARCH_DIR="$ROOT/encrypted"
LOG="$ROOT/backup.log"
STATUS="$ROOT/LAST_STATUS"
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

mkdir -p "$ROOT" "$ARCH_DIR"
chmod 700 "$ROOT" "$ARCH_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
STAGE=""
GNUPGHOME_TMP=""

log() { echo "$(date -Is) $*" | tee -a "$LOG"; }
fail() {
  log "FAIL: $*"
  echo "FAIL $(date -Is) $*" > "$STATUS"
  logger -t transport-sahayak-backup -p user.err "backup FAILED: $*" 2>/dev/null || true
  exit 1
}
cleanup() {
  [ -n "$STAGE" ] && [ -d "$STAGE" ] && { find "$STAGE" -type f -exec shred -u {} + 2>/dev/null || true; rm -rf "$STAGE"; }
  [ -n "$GNUPGHOME_TMP" ] && rm -rf "$GNUPGHOME_TMP"
}
trap cleanup EXIT
trap 'fail "unexpected error at line $LINENO"' ERR

# ── 1. preflight ──────────────────────────────────────────────────────────────
free_kb="$(df -Pk "$ROOT" | awk 'NR==2{print $4}')"
last_kb="$( { ls -1t "$ARCH_DIR"/*.tar.gpg 2>/dev/null || true; } | head -1 | xargs -r du -k | awk '{print $1}')"
need_kb=$(( MIN_FREE_GB * 1024 * 1024 + ${last_kb:-51200} * MULTIPLIER ))
if [ "$free_kb" -lt "$need_kb" ]; then
  fail "disk preflight: $((free_kb/1024)) MB free < required $((need_kb/1024)) MB (reserve ${MIN_FREE_GB} GB for shared workloads)"
fi
for c in ts-app-db ts-signals-db; do
  sudo -n docker inspect -f '{{.State.Health.Status}}' "$c" 2>/dev/null | grep -q healthy || fail "container $c not healthy"
done
if [ ! -s "$KEY" ]; then
  install -m 600 /dev/null "$KEY"
  head -c 48 /dev/urandom | base64 -w0 > "$KEY"
  log "created new backup encryption key at $KEY (copy it OFF this server)"
fi
[ "$(stat -c %a "$KEY")" = 600 ] || chmod 600 "$KEY"

# ── 2. dump into private staging ─────────────────────────────────────────────
STAGE="$(mktemp -d "$ROOT/.stage.XXXXXX")"
log "start $STAMP (free $((free_kb/1024/1024)) GB)"
TS_SECRETS_DIR="$SECRETS_DIR" "$HERE/backup.sh" "$STAGE/$STAMP" >> "$LOG" 2>&1 || fail "backup.sh failed (see $LOG)"
for f in app-db.dump signals-db.dump secrets.tar.gz MANIFEST; do
  [ -s "$STAGE/$STAMP/$f" ] || fail "missing or empty $f"
done

# ── 3. encrypt (single archive), verify it decrypts, drop plaintext ──────────
GNUPGHOME_TMP="$(mktemp -d)"
OUT="$ARCH_DIR/transport-sahayak-$STAMP.tar.gpg"
tar -C "$STAGE" -cf - "$STAMP" | GNUPGHOME="$GNUPGHOME_TMP" gpg --batch --yes --quiet \
  --pinentry-mode loopback --passphrase-file "$KEY" --symmetric --cipher-algo AES256 \
  --compress-algo zlib --output "$OUT.part" || fail "encryption failed"
GNUPGHOME="$GNUPGHOME_TMP" gpg --batch --quiet --pinentry-mode loopback --passphrase-file "$KEY" \
  --decrypt "$OUT.part" 2>/dev/null | tar -tf - >/dev/null || fail "encrypted archive failed its decrypt/list check"
mv "$OUT.part" "$OUT"
chmod 600 "$OUT"
sha256sum "$OUT" | sed "s#  .*/#  #" > "$OUT.sha256"

# ── 4. retention ─────────────────────────────────────────────────────────────
ls -1t "$ARCH_DIR"/*.tar.gpg | tail -n +$((KEEP + 1)) | while read -r old; do
  rm -f "$old" "$old.sha256"; log "retention: removed $(basename "$old")"
done
while [ "$(du -sm "$ARCH_DIR" | awk '{print $1}')" -gt "$MAX_TOTAL_MB" ] && [ "$(ls -1 "$ARCH_DIR"/*.tar.gpg | wc -l)" -gt 1 ]; do
  old="$(ls -1tr "$ARCH_DIR"/*.tar.gpg | head -1)"; rm -f "$old" "$old.sha256"; log "size cap: removed $(basename "$old")"
done
# Keep the log bounded too.
[ "$(wc -l < "$LOG")" -gt 5000 ] && tail -n 2000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"

size="$(du -h "$OUT" | awk '{print $1}')"
log "OK $(basename "$OUT") ($size); archives kept: $(ls -1 "$ARCH_DIR"/*.tar.gpg | wc -l)"
echo "OK $(date -Is) $(basename "$OUT") $size" > "$STATUS"
logger -t transport-sahayak-backup "backup OK: $(basename "$OUT") ($size)" 2>/dev/null || true
