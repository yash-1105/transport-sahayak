# Transport Sahayak — Self-Hosted Deployment

Everything runs on one office server as the independent Docker Compose project
**`transport-sahayak`**. External providers are limited to **Novita** (LLM
reasoning) and **Sarvam** (speech). There is no Google Cloud, Google Maps,
Gemini, Vertex, Supabase, Vercel, Railway, Anthropic or ElevenLabs dependency.

> POC disclaimer (unchanged): nothing here dispatches real vehicles, tracks
> ambulances or receives facility acknowledgements. Dispatch is a notification
> record only; drive times are road-network estimates (see §8).

---

## 1. Architecture

```
 browser ──HTTPS (manual TLS front, §10)──▶ 127.0.0.1:8091  ts-proxy (nginx)
                                            │  /            → ts-web:3000  (Next.js 16, standalone)
                                            │  /api/*       → ts-web       (auth, CSRF, rate limits)
                                            │  /ws/*        → ts-backend:8000 (FastAPI; ticket-authenticated)
                                            │  /exotel/ws   → ts-backend   (token-authenticated)
                                            │  /map/*       → static style, PMTiles, glyphs, sprites
 edge network ─────────────────────────────┼─────────────────────────────────────────────
 internal network (no internet route)      │
   ts-app-db       postgres:16   accounts, sessions, profiles, Suraksha Mitra, potholes,
                                 accidents, call metrics, ambiguity reviews
   ts-signals-api  Signals DPG (pinned upstream, §6) — control_room + responder domains
   ts-signals-db   postgres:17   Signals incidents, registry, actions, identities
   ts-signals-redis redis:7.2
   ts-osrm         OSRM v5.25 (MLD, car) — matrix + route geometry
   ts-nominatim    Nominatim 5.1 — reverse + landmark (forward) geocoding
```

| Concern | Before | Now |
|---|---|---|
| LLM (chat, voice, severity, extraction, cleaning) | Gemini Flash / Live (Vertex), Anthropic | **Novita** — per-task models (§4) |
| English voicebot | Gemini Live native audio + Google Cloud TTS briefing | Saaras v3 `en-IN` → Novita → Bulbul v3 `en-IN` (shared Hindi pipeline) |
| Hindi voicebot | Saaras v3 → Gemini text → Bulbul v3 | Saaras v3 → **Novita** → Bulbul v3 (pipeline unchanged) |
| Assamese voicebot | Saaras → Gemini → ElevenLabs | Saaras `as-IN` → Novita → Bulbul `as-IN` **when Sarvam enables it**; on-screen text until then (§5) |
| `/ws/voice` STT | Google Chirp | Sarvam Saaras v3 streaming |
| Accounts / data | Supabase (auth + RLS, browser-direct) | Local PostgreSQL + backend auth (scrypt, HttpOnly session cookie, CSRF, rate limits) |
| Map | Google Maps JS | MapLibre GL 6 + self-hosted PMTiles (OpenMapTiles schema, OSM Bright) |
| Routing / ETAs | Google Routes `TRAFFIC_AWARE` | OSRM road-network estimates (**no live traffic**) |
| Geocoding | Nominatim public + Google | Self-hosted Nominatim (NE-India extract) |
| POI ingestion → registry | Google Places sync | Offline OSM extraction → Aggregator registry |
| Signals DPG | Railway | Self-hosted container, same contract |
| Hosting | Vercel + Railway | This server, Compose project `transport-sahayak` |

Directory layout (all under `/home/claudeuser/Yash`):

| Path | What |
|---|---|
| `transport-sahayak/` | this repo; `deploy/` holds every deployment artefact |
| `signals-dpg/` | upstream Signals DPG checkout at the pinned commit (§6) |
| `transport-sahayak-data/` | OSM extract, OSRM graph, PMTiles, fonts/sprites, POI file (not in Git) |
| `transport-sahayak-backups/` | backups (mode 0700, not in Git) |
| `~/.config/transport-sahayak/` | secrets (mode 0700, files 0600) |

---

## 2. Secrets

| File | Contents | Origin |
|---|---|---|
| `secrets.env` | `NOVITA_API_KEY`, `NOVITA_BASE_URL`, `SARVAM_API_KEY`, `SARVAM_STT_MODEL`, `SARVAM_TTS_MODEL` | provided |
| `generated.env` | `APP_DB_PASSWORD`, `SIGNALS_DB_PASSWORD`, `SIGNALS_REDIS_PASSWORD`, `NOMINATIM_PASSWORD`, `SESSION_SECRET`, `WS_TICKET_SECRET`, `BACKEND_INTERNAL_TOKEN`, `EXOTEL_WS_TOKEN`, `SIGNALS_AUTH_SECRET`, `SIGNALS_PII_KEY` | generated (`openssl rand`) |
| `signals-keys.env` | `SIGNALS_AGG_ORG_ID`, `SIGNALS_API_KEY`, `SIGNALS_REGISTRY_API_KEY`, `SIGNALS_SERVICE_ORG_ID`, `SIGNALS_SERVICE_KEY` | written by `ts.sh bootstrap-signals` |

`deploy/ts.sh` passes these to Compose with `--env-file`; nothing secret is in
the repo, in images, or in `NEXT_PUBLIC_*`. Generate a fresh `generated.env`:

```bash
umask 077; f=~/.config/transport-sahayak/generated.env
for k in APP_DB_PASSWORD SIGNALS_DB_PASSWORD SIGNALS_REDIS_PASSWORD NOMINATIM_PASSWORD \
         SESSION_SECRET WS_TICKET_SECRET BACKEND_INTERNAL_TOKEN EXOTEL_WS_TOKEN SIGNALS_AUTH_SECRET; do
  echo "$k=$(openssl rand -hex 32)"; done > "$f"
echo "SIGNALS_PII_KEY=$(openssl rand -base64 32)" >> "$f"
```

Never rotate `APP_DB_PASSWORD` / `SIGNALS_DB_PASSWORD` / `NOMINATIM_PASSWORD`
casually — the existing volumes were initialised with them.

---

## 3. Deploy from scratch

```bash
cd /home/claudeuser/Yash
git clone https://github.com/yash-1105/transport-sahayak.git
git clone https://github.com/Blue-Dots-Economy/Signals-DPG.git signals-dpg
git -C signals-dpg checkout -b transport-sahayak-pin a32ac2d16e0737e8e11ca01905866db4eb1a7de5
cd transport-sahayak

deploy/scripts/prepare-map-data.sh          # OSM extract, OSRM graph, PMTiles, glyphs, POIs (~30 min, needs ~15 GB free)
deploy/ts.sh up -d --build                  # all services; Nominatim's first import takes ~1–2 h
deploy/ts.sh ps                             # wait until every service is (healthy)

deploy/ts.sh bootstrap-signals              # DPG orgs / identities / keys (idempotent)
deploy/ts.sh up -d --force-recreate web     # web picks up signals-keys.env
deploy/ts.sh seed-registry                  # 58 curated + synthetic responder fixtures (idempotent)
deploy/ts.sh ingest-osm                     # OSM POIs → registry (idempotent)
printf '%s' "$PASSWORD" | deploy/ts.sh create-user --email ops@example.org --role operator --name "Duty Officer"
```

Updating to a new commit:

```bash
git pull && deploy/ts.sh up -d --build web backend   # migrations run automatically on web start
curl -s http://127.0.0.1:8091/api/health            # {"ok":true,"db":true,"commit":"<sha>"}
```

`/api/health` reports the commit baked into the running web image — compare it
with `git rev-parse --short=12 HEAD`.

### Resource limits (Compose `deploy.resources.limits`)

| Service | CPU | Memory |
|---|---|---|
| proxy | 0.5 | 128M |
| web | 1.0 | 768M |
| backend | 1.5 | 1.5G |
| app-db | 1.0 | 512M |
| signals-api | 1.0 | 768M |
| signals-db | 1.0 | 768M |
| signals-redis | 0.5 | 192M |
| osrm | 1.0 | 1G |
| nominatim | 2.0 | 3G |

Idle footprint measured on this server: ≈0.9 GB RAM total, <2 % CPU. Disk:
≈1.3 GB data directory, ≈1.8 GB volumes (Nominatim 1.7 GB), ≈0.9 GB images.
Logs: json-file, 10 MB × 3 per container.

---

## 4. Models (Novita, OpenAI-compatible, `https://api.novita.ai/openai`)

Configured in `deploy/config/backend.env`; change and run
`deploy/ts.sh up -d backend` (no rebuild needed).

| Task | Env var | Model | Fallback |
|---|---|---|---|
| Hindi voice reasoning | `NOVITA_MODEL_VOICE_HI` | `zai-org/glm-5.3-flash` | `tencent/hy4-flash` |
| English voice reasoning | `NOVITA_MODEL_VOICE_EN` | `zai-org/glm-5.3-flash` | `tencent/hy4-flash` |
| Assamese voice reasoning | `NOVITA_MODEL_VOICE_AS` | `zai-org/glm-5.3-flash` | `tencent/hy4-flash` |
| Text chatbot | `NOVITA_MODEL_CHAT` | `tencent/hy4-flash` | `zai-org/glm-5.3-flash` |
| Severity classification escalation | `NOVITA_MODEL_SEVERITY` | `zai-org/glm-5.3-flash` | `deepseek/deepseek-v4.1-flash` |
| Hazard-signal extraction | `NOVITA_MODEL_EXTRACT` | `zai-org/glm-5.3-flash` | `deepseek/deepseek-v4.1-flash` |
| Transcript cleaning | `NOVITA_MODEL_CLEAN` | `zai-org/glm-5.3-flash` | `deepseek/deepseek-v4.1-flash` |

`NOVITA_REASONING_EFFORT=none` disables extended reasoning. Timeouts and retries
are bounded: `NOVITA_TIMEOUT_S` (8 s), `VOICE_LLM_TIMEOUT_S` (6 s),
`VOICE_LLM_ATTEMPTS` (2, then the fallback model), `CHAT_LLM_TIMEOUT_S`,
`CHAT_LLM_ATTEMPTS`, `VOICE_BRIEFING_TIMEOUT_S`. Every call logs one line with
`[llm] task= model= ok= prompt_tokens= completion_tokens= ttft_ms= total_ms=`
and no prompt or completion text. Per-task totals are served at the backend's
internal `/metrics/llm`, which requires `x-internal-token` and is not routed by
the proxy. A warning is logged when a model returns reasoning tokens despite
`none`. Fallbacks are other Novita models only;
there is no other provider. The benchmark and rationale are in
[`docs/MODEL_SELECTION.md`](docs/MODEL_SELECTION.md).

Severity stays **rule-first** (`severity_engine/engine.py`). The LLM only reads
free text into schema-validated fields; it can never override a rule or choose
dispatch actions. If Novita is unavailable the engine degrades to rules plus the
explicit flags and reports `llmUsed: false`.

---

## 5. Voice

All three locales use one implementation, `HindiDispatcherSession`, with
`EnglishDispatcherSession` / `AssameseDispatcherSession` language subclasses. The
pipeline is Saaras v3 (server VAD) → Novita tool-calling → Bulbul v3, 24 kHz
PCM16 out. It keeps the same fast path, barge-in, tools, `next_question`
sequencing, briefing and WebSocket protocol (`ready`, `status`, `form_update`,
`request_location`, `submitted`, `dispatch_update`, `call_complete`,
`transcript`, `interrupted`, `tts_text`, binary PCM).

| | Hindi | English | Assamese |
|---|---|---|---|
| Bulbul speaker | `shubh` (unchanged) | `priya` (`SARVAM_TTS_SPEAKER_EN`) | — |
| TTS | Bulbul `hi-IN` | Bulbul `en-IN` | **Unavailable**: Bulbul `as-IN` returns HTTP 400 on this account (beta-gated). Replies are sent as `tts_text` and shown on screen. `ASSAMESE_TTS=auto` re-probes each call and switches to audio automatically if Sarvam enables it. |

Live measurements on this server (synthetic callers synthesised with Bulbul, real
Saaras/Novita/Bulbul, `scripts/voice_e2e.py`, small samples, 2026-12-12):

| | Hindi | English |
|---|---|---|
| Saaras finalisation after VAD end | ~0.1 s (server) / ~1.0 s client-observed | ~0.07 s / ~1.0 s |
| Novita reasoning, fast-path turn (median, range) | 2.0 s (1.1–2.6 s) | 1.0 s (0.9–1.4 s) |
| Novita reasoning, submit turn | 3.4–4.5 s | 3.4 s |
| Bulbul time to first audio | ~0.24 s | ~0.24 s |
| End of caller speech → first agent audio (median) | 3.95 s | 2.72 s |
| Full call submitted + briefing + `call_complete` | ✔ | ✔ |
| Barge-in during an agent reply | ✔ | ✔ |

For comparison, the earlier Gemini measurements for Hindi were a per-call median
of 1.1–1.4 s and a fast-path turn of 1.0–1.6 s. Novita Hindi reasoning is
therefore somewhat slower; English matches that earlier figure. These numbers
came from synthetic audio sent over the Docker network. Real microphone and
phone-network latency has **not** been measured (§12).

Fillers (`HINDI_FILLER`) are off. In the original code their pre-warm raised an
AttributeError, so they never played in production. That bug is now fixed, but
enabling fillers would change the call experience, so they stay off by default.

---

## 6. Signals DPG and the Aggregator registry

Pinned upstream: `a32ac2d16e07` (see [`deploy/signals/PIN.md`](deploy/signals/PIN.md)).
Newer upstream versions reject the unchanged `road_safety` contract. The
contract `signals/road_safety.network.json` is bind-mounted read-only; the one
addition is the `openstreetmap` value in the Data Origin enum.

`deploy/ts.sh bootstrap-signals` (`deploy/signals/bootstrap.mjs`) is
**idempotent**. A key that still verifies is kept; one that doesn't is rotated.
It creates:

| Identity | Type | Purpose |
|---|---|---|
| `aggregator-dpg` org + service user/key | `network_service` | upstream service identity for aggregator admin |
| `assam-transport` aggregator org (`SIGNALS_AGG_ORG_ID`) | aggregator, domains `control_room`, `responder` | read-only coordinator, dashboard + rollups |
| `transport-sahayak-ingest` org + `responder-registry@…` user (`SIGNALS_REGISTRY_API_KEY`) | `network_service`, onboarded by the aggregator | **only** writer of responder registry items |
| `control-room@…` user (`SIGNALS_API_KEY`) | member of aggregator org | publishes `control_room` incidents, severity updates, dispatch actions |

The rest of the DPG behaves as before:

- **Responders:** all responder and service entities reach the app through
  `GET /api/aggregator/responders`, which reads the registry. Those entities are
  curated and synthetic fixtures (`seed-registry`), OSM POIs (`ingest-osm`), and
  volunteers mirrored on Suraksha Mitra registration.
- **Dispatch:** dispatch targets are resolved live by Facility ID. The dispatch
  action is created with status `created` and is never advanced (notification
  record only).
- **Instance URL:** the contract declares both domains at `http://localhost:2742`.
  That URL is the instance identity carried in actions (`SIGNALS_INSTANCE_URL`);
  the web app reaches the API at `http://signals-api:2742`. Port 2742 is never
  published.
- **Operator Network tab:** shows the dashboard, metrics and CSV/JSON export
  (`/api/signals/dashboard[/export]`). It is restricted to operators on the
  backend.

---

## 7. Authentication and the application database

Supabase is gone. `db/migrations/0001_init.sql` holds the translated schema and
is applied automatically by `scripts/db-migrate.mjs` when web starts. The
migrator takes an advisory lock and records applied files in
`schema_migrations`.

- **Passwords:** scrypt (N=2¹⁵, r=8, p=1, 16-byte salt), compared in constant
  time. Login for an unknown email does the same scrypt work, so timing doesn't
  reveal which emails exist.
- **Sessions:** a random 32-byte token in the `ts_session` cookie (HttpOnly,
  SameSite=Lax, and Secure over HTTPS). Only its SHA-256 is stored.
  `SESSION_TTL_DAYS=7`.
- **CSRF:** `src/proxy.ts` rejects any state-changing `/api` request whose
  `Origin` is not this host, unless `Sec-Fetch-Site: same-origin` is present.
- **Roles:** `citizen`, `operator`, `admin`. Signup only ever creates citizens.
  Staff accounts come from `deploy/ts.sh create-user` (password read on stdin,
  minimum 12 characters; no default passwords exist). Ownership and operator
  checks run on the server in every route. The UI hiding is cosmetic only.
- **Rate limits** (in memory per web process, keyed on `X-Real-IP`):

  | Endpoint | Limit |
  |---|---|
  | signup | 5 / 15 min |
  | signin | 10 / 5 min |
  | ws-ticket | 30 / 10 min |
  | assess | 20 / min |
  | guess | 30 / min |
  | voice-clean | 20 / min |
  | routing | 60 / min |
  | geocode | 120 / min |
  | potholes, accidents, call-metrics | 20 / 10 min |
  | signals publish / update | 30 / 10 min |
  | signals dispatch | 40 / 10 min |

  nginx adds `ts_api` at 20 r/s and `ts_ws` at 2 r/s per IP.
- **WebSockets:** `/ws/voice`, `/ws/dispatcher` and `/ws/chat` require a
  single-use HMAC ticket. Tickets are minted by `/api/ws-ticket`, live 300 s at
  most, and are bound to a scope. A bad ticket gets an error frame and close
  code 4401. `/exotel/ws` requires `?token=EXOTEL_WS_TOKEN`; a bad token is
  closed with 1008.
- **Historical data:** no Supabase or Signals exports were available, so both
  databases were initialised fresh. If exports turn up, load users with
  `create-user`, or with a one-off script that copies Supabase `auth.users`
  bcrypt hashes. Note that the verifier only accepts scrypt, so migrated users
  would need a password reset. Load the domain tables with `psql` into the
  matching columns, after a dry run on a scratch database as in §9.

---

## 8. Maps, routing, geocoding

- **Data:** © OpenStreetMap contributors (ODbL), shown in the map attribution.
  The source extract is Geofabrik `asia/india/north-eastern-zone`, which covers
  all of Assam. Tiles use the OpenMapTiles schema with the OSM Bright style
  (BSD-3 / CC-BY 4.0) and Noto Sans glyphs. Everything is served from `/map/*`;
  no public tile server is contacted.
- **Drive times:** OSRM road-network estimates using typical free-flow speeds.
  There is **no live traffic source**. The UI wording now reads "road-network
  estimate, no live traffic" instead of "current traffic". The routing calls sit
  behind `src/lib/server/routing.ts`, so a licensed traffic provider can be
  added later.
- **Geocoding:** self-hosted Nominatim. It handles reverse geocoding for pins and
  forward landmark geocoding for phone calls. The public Nominatim endpoint is
  never called.
- **POIs:** refresh with `deploy/scripts/prepare-map-data.sh osm`, then `pois`,
  then `deploy/ts.sh ingest-osm`.

**Capability differences from Google:**

| | Google (before) | OSM (now) |
|---|---|---|
| Fuel stations | ≈151 | 38 |
| Police stations | — | 11, plus the 5 curated ones |
| Live traffic in ETAs | yes | none |
| Opening hours | yes | none |
| Ratings | yes | none |

Coverage is otherwise similar: hospitals 71, pharmacies 214, car repair 179.
Google Places content was **not** reused.

---

## 9. Backup, restore, rollback

```bash
deploy/scripts/backup.sh                    # → ../transport-sahayak-backups/<UTC>/ (0700/0600)
```

A backup contains app-db and signals-db `pg_dump -Fc` files, a Redis snapshot,
the secrets tarball and a MANIFEST (git commit, image IDs, sha256 sums). It runs
online, with no downtime. Copy it **off the server**, because it holds secrets
and personal data. Schedule it from cron, for example
`15 2 * * * /home/claudeuser/Yash/transport-sahayak/deploy/scripts/backup.sh >/dev/null 2>&1`.

**Restore** (destructive to this project only; asks you to type `RESTORE`):

```bash
deploy/scripts/restore.sh ../transport-sahayak-backups/<UTC>
```

It stops web and signals-api, runs `pg_restore --clean` on both databases, then
starts them again. To verify a backup without touching live data:

```bash
docker exec -i ts-app-db sh -c 'createdb -U transport_sahayak verify && pg_restore -U transport_sahayak -d verify --no-owner' < app-db.dump
# compare counts, then: docker exec ts-app-db dropdb -U transport_sahayak verify
```

**Rollback of code:**

```bash
git checkout <previous-sha>
deploy/ts.sh up -d --build web backend
```

Migrations are forward-only and additive. If a migration has to be reverted,
restore the pre-upgrade backup.

**Remove the whole stack** (other projects are not affected):

```bash
deploy/ts.sh down        # keeps volumes
deploy/ts.sh down -v     # DELETES this project's volumes
```

---

## 10. Public HTTPS (manual)

The proxy binds `127.0.0.1:8091` only. The browser microphone, geolocation and
Exotel all require HTTPS/WSS, so going public needs three things:

1. An **authorised hostname** whose DNS points to this server.
2. A TLS terminator in front of 8091, either the host's existing ingress (e.g.
   an nginx site plus certbot) or a new one approved by the server owner. It
   must:
   - forward `Host`, and set `X-Forwarded-Proto https` and `X-Real-IP` (the
     rate limiter keys on it);
   - pass WebSocket upgrades for `/ws/` and `/exotel/`, with a read timeout of
     at least 3600 s.
3. A check that `https://<host>/api/health` and `https://<host>/exotel/health`
   both answer.

Session cookies become `Secure` automatically once requests arrive over HTTPS.

---

## 11. Exotel

The Exotel URL, once the HTTPS hostname exists:

```
wss://<host>/exotel/ws?token=<EXOTEL_WS_TOKEN>[&locale=hi-IN|en-IN|as-IN]
```

Read the token on the server with
`sed -n 's/^EXOTEL_WS_TOKEN=//p' ~/.config/transport-sahayak/generated.env`.
The locale can also come from the applet's `custom_parameters.locale`; the
default is `hi-IN`. Updating the Exotel applet is a **manual, owner-approved**
step, and nothing here changes the Exotel account. The protocol was verified
without placing a call (`scripts/protocol_e2e.py exotel`):

- an unauthenticated stream is closed with 1008;
- the greeting streams back as 8 kHz PCM16 media frames;
- caller audio gets a spoken reply.

Details: `integrations/exotel/README.md`.

---

## 12. Tests

| Suite | Command | Coverage |
|---|---|---|
| Python unit/regression | `python tests.py` | severity engine, classifier, dispatcher, Exotel, WS auth, Novita adapters; no network |
| Type check / build / lint | `npm run typecheck && npm run build && npx eslint` | |
| HTTP end-to-end (43 checks) | `OPERATOR_EMAIL=… OPERATOR_PASSWORD=… python3 scripts/selfhost_smoke.py` | auth, CSRF, profiles, Mitra + registry mirror, reports, routing, geocoding, Signals publish/update/dispatch, dashboard, export, WS tickets |
| Live voice | `docker cp scripts/voice_e2e.py ts-backend:/tmp/ && docker exec ts-backend python /tmp/voice_e2e.py hi-IN` (`en-IN`, `as-IN`) | full synthetic call through Sarvam + Novita |
| Live protocols | `docker cp scripts/protocol_e2e.py ts-backend:/tmp/ && docker exec ts-backend python /tmp/protocol_e2e.py all` | `/ws/chat`, `/ws/voice`, `/exotel/ws` |

The live scripts call paid APIs, but each run is small (a few cents).

These still need a human: real-microphone browser calls in all three languages
(echo, barge-in by voice, audio quality), browser geolocation over HTTPS, and a
real Exotel phone call.

---

## 13. Troubleshooting

| Symptom | Check |
|---|---|
| Service layers empty / `source:"no_key"` | `signals-keys.env` present? `deploy/ts.sh up -d --force-recreate web` |
| Dispatch 422 `INVALID_TARGET_INSTANCE` / `TARGET_ITEM_NOT_FOUND` | `SIGNALS_INSTANCE_URL` must equal the contract's `instances[].url` and Signals' `API_DOMAIN`; items carry the URL they were created with |
| Signals PATCH `INVALID_ITEM_STATE` after editing the contract | stale compiled-schema cache in the container's tmpdir — `deploy/ts.sh up -d --force-recreate signals-api` |
| POST returns 403 `csrf` behind a new proxy | the front proxy must forward `Host` (with port) and `X-Forwarded-Proto` |
| Everyone rate-limited together | front proxy is not setting `X-Real-IP` |
| WebSocket closes 4401 | ticket expired or reused (page reload mints a new one); `WS_TICKET_SECRET` identical in web and backend |
| Voice says "technical problem" | `deploy/ts.sh logs backend \| grep -E "novita|Saaras|Bulbul"`; `[latency]` lines show per-stage timings |
| Assamese has no audio | expected until Sarvam enables Bulbul `as-IN` (log: `Bulbul as-IN unavailable (HTTP 400)`) |
| Nominatim unhealthy for hours | first import runs ≤2 h; check free disk (never enable a flatnode file for a regional import — it is sized for the planet and filled this disk once) |
| Map blank | `curl -I http://127.0.0.1:8091/map/tiles/region.pmtiles` must be 200/206; worker at `/map/maplibre-gl-worker.mjs` |
