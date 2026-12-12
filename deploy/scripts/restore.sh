#!/usr/bin/env bash
# Restore a backup made by backup.sh INTO THIS PROJECT'S databases only.
#   deploy/scripts/restore.sh <backup-dir> [--app] [--signals]   (default: both)
# DESTRUCTIVE for the target DBs (pg_restore --clean). Stops web + signals-api
# while restoring; never touches other Compose projects.
set -euo pipefail
SRC="${1:?usage: restore.sh <backup-dir> [--app] [--signals]}"; shift || true
DO_APP=1; DO_SIG=1
if [ $# -gt 0 ]; then DO_APP=0; DO_SIG=0; for a in "$@"; do [ "$a" = --app ] && DO_APP=1; [ "$a" = --signals ] && DO_SIG=1; done; fi
TS="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/ts.sh"
SUDO=""; docker info >/dev/null 2>&1 || SUDO="sudo"
read -r -p "Restore $SRC into transport-sahayak DBs (overwrites current data)? type RESTORE: " ok
[ "$ok" = RESTORE ] || { echo aborted; exit 1; }
"$TS" stop web signals-api
if [ $DO_APP = 1 ]; then
  $SUDO docker exec -i ts-app-db pg_restore -U transport_sahayak -d transport_sahayak --clean --if-exists --no-owner < "$SRC/app-db.dump"
  echo "[restore] app-db restored"
fi
if [ $DO_SIG = 1 ]; then
  $SUDO docker exec -i ts-signals-db pg_restore -U signals -d signals --clean --if-exists --no-owner < "$SRC/signals-db.dump"
  echo "[restore] signals-db restored (restore secrets.tar.gz too if keys differ)"
fi
"$TS" up -d web signals-api
