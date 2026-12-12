# Transport Sahayak — Next.js web (UI + server routes: auth, reports, routing,
# geocoding, DPG integration). Standalone output, non-root, no external keys.
FROM node:22.21.1-alpine3.22 AS deps
WORKDIR /app
COPY package.json package-lock.json ./
COPY scripts/copy-map-worker.mjs ./scripts/copy-map-worker.mjs
RUN npm ci --no-audit --no-fund

FROM node:22.21.1-alpine3.22 AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN node scripts/copy-map-worker.mjs && npm run build

FROM node:22.21.1-alpine3.22 AS run
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PORT=3000 HOSTNAME=0.0.0.0
RUN addgroup -S -g 10001 app && adduser -S -u 10001 -G app app
COPY --from=build --chown=app:app /app/.next/standalone ./
COPY --from=build --chown=app:app /app/.next/static ./.next/static
COPY --from=build --chown=app:app /app/public ./public
# Migration runner + account provisioning (pg is traced into standalone
# node_modules by the server routes; copied explicitly to be safe).
COPY --from=build --chown=app:app /app/node_modules/pg ./node_modules/pg
COPY --from=build --chown=app:app /app/node_modules/pg-protocol ./node_modules/pg-protocol
COPY --from=build --chown=app:app /app/node_modules/pg-types ./node_modules/pg-types
COPY --from=build --chown=app:app /app/node_modules/pg-pool ./node_modules/pg-pool
COPY --from=build --chown=app:app /app/node_modules/pg-connection-string ./node_modules/pg-connection-string
COPY --from=build --chown=app:app /app/node_modules/pgpass ./node_modules/pgpass
COPY --from=build --chown=app:app /app/node_modules/split2 ./node_modules/split2
COPY --from=build --chown=app:app /app/node_modules/postgres-array ./node_modules/postgres-array
COPY --from=build --chown=app:app /app/node_modules/postgres-bytea ./node_modules/postgres-bytea
COPY --from=build --chown=app:app /app/node_modules/postgres-date ./node_modules/postgres-date
COPY --from=build --chown=app:app /app/node_modules/postgres-interval ./node_modules/postgres-interval
COPY --from=build --chown=app:app /app/node_modules/xtend ./node_modules/xtend
COPY --from=build --chown=app:app /app/node_modules/pg-int8 ./node_modules/pg-int8
COPY --chown=app:app db/migrations ./db/migrations
COPY --chown=app:app scripts/db-migrate.mjs scripts/create-user.mjs ./scripts/
COPY --chown=app:app deploy/web-entrypoint.sh /usr/local/bin/web-entrypoint.sh
ARG GIT_COMMIT=unknown
ENV GIT_COMMIT=${GIT_COMMIT}
LABEL org.opencontainers.image.revision=${GIT_COMMIT}
USER app
EXPOSE 3000
ENTRYPOINT ["/bin/sh", "/usr/local/bin/web-entrypoint.sh"]
CMD ["node", "server.js"]
