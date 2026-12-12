#!/bin/sh
# Apply pending DB migrations (idempotent, advisory-locked), then start Next.js.
set -e
node /app/scripts/db-migrate.mjs
exec "$@"
