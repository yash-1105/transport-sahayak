#!/usr/bin/env bash
# Wrapper for the transport-sahayak Compose project. Injects secrets that live
# OUTSIDE the repo (mode 0600) and the non-secret deployment paths, then runs
# `docker compose` for THIS project only. Never touches other projects.
#
#   deploy/ts.sh up -d --build          # build + start everything
#   deploy/ts.sh ps                     # status / health
#   deploy/ts.sh logs -f backend
#   deploy/ts.sh bootstrap-signals      # idempotent DPG orgs/identities/keys
#   deploy/ts.sh seed-registry          # idempotent curated/synthetic fixtures → registry
#   deploy/ts.sh ingest-osm             # OSM POIs → registry (idempotent)
#   deploy/ts.sh create-user --email x@y --role operator   # password on stdin
#   deploy/ts.sh backup [dir]           # see SELF_HOSTED_DEPLOYMENT.md
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
SECRETS_DIR="${TS_SECRETS_DIR:-$HOME/.config/transport-sahayak}"
export TS_DATA_DIR="${TS_DATA_DIR:-$(cd "$REPO/.." && pwd)/transport-sahayak-data}"
export SIGNALS_DPG_DIR="${SIGNALS_DPG_DIR:-$(cd "$REPO/.." && pwd)/signals-dpg}"
export GIT_COMMIT="${GIT_COMMIT:-$(git -C "$REPO" rev-parse --short=12 HEAD 2>/dev/null || echo unknown)}"
export SIGNALS_DPG_COMMIT="$(git -C "$SIGNALS_DPG_DIR" rev-parse --short=12 HEAD 2>/dev/null || echo pinned)"
ENV_ARGS=()
for f in "$SECRETS_DIR/secrets.env" "$SECRETS_DIR/generated.env" "$SECRETS_DIR/signals-keys.env"; do
  [ -f "$f" ] && ENV_ARGS+=(--env-file "$f")
done
SUDO=""; docker info >/dev/null 2>&1 || SUDO="sudo -E"
dc() { $SUDO docker compose -f "$HERE/docker-compose.yml" --project-directory "$HERE" "${ENV_ARGS[@]}" "$@"; }

# Read one KEY from an env file without sourcing (values never echoed).
env_get() { [ -f "$2" ] && sed -n "s/^$1=//p" "$2" | tail -1 || true; }

case "${1:-}" in
  bootstrap-signals)
    # Signals must be up (migrated) first: deploy/ts.sh up -d signals-api
    KEYS="$SECRETS_DIR/signals-keys.env"
    OUT="$(mktemp -d "$SECRETS_DIR/.bootstrap.XXXXXX")"
    trap 'rm -rf "$OUT"' EXIT
    chmod 0777 "$OUT"   # container runs as uid 1000 (node); dir is inside the 0700 secrets dir
    export EXISTING_SIGNALS_SERVICE_KEY="$(env_get SIGNALS_SERVICE_KEY "$KEYS")"
    export EXISTING_SIGNALS_API_KEY="$(env_get SIGNALS_API_KEY "$KEYS")"
    export EXISTING_SIGNALS_REGISTRY_API_KEY="$(env_get SIGNALS_REGISTRY_API_KEY "$KEYS")"
    dc run --rm --no-deps -T \
      -v "$HERE/signals/bootstrap.mjs:/app/apps/api/scripts/ts_bootstrap.mjs:ro" \
      -v "$OUT:/out" \
      -e EXISTING_SIGNALS_SERVICE_KEY -e EXISTING_SIGNALS_API_KEY -e EXISTING_SIGNALS_REGISTRY_API_KEY \
      signals-api node apps/api/scripts/ts_bootstrap.mjs
    install -m 0600 /dev/null "$KEYS.new"
    cat "$OUT/signals-keys.env" > "$KEYS.new"
    mv -f "$KEYS.new" "$KEYS"
    echo "signals keys stored in $KEYS (0600). Restart web to pick them up: deploy/ts.sh up -d web"
    ;;
  seed-registry)
    # Curated hospitals/police + synthetic (sample:true) posts → responder registry.
    dc run --rm --no-deps -T \
      -v "$REPO/scripts/bootstrap-aggregator.mjs:/seed/scripts/bootstrap-aggregator.mjs:ro" \
      -v "$REPO/data:/seed/data:ro" \
      --entrypoint node web /seed/scripts/bootstrap-aggregator.mjs
    ;;
  ingest-osm)
    dc exec -T web node -e '
      fetch("http://127.0.0.1:3000/api/aggregator/sync", { method: "POST",
        headers: { "x-internal-token": process.env.BACKEND_INTERNAL_TOKEN } })
        .then(async (r) => { console.log(r.status, await r.text()); process.exit(r.ok ? 0 : 1); })
        .catch((e) => { console.error(e.message); process.exit(1); });'
    ;;
  create-user)
    shift
    dc exec -T web node scripts/create-user.mjs "$@"
    ;;
  backup)
    exec "$HERE/scripts/backup.sh" "${2:-}"
    ;;
  *)
    dc "$@"
    ;;
esac
