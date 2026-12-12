# Transport Sahayak — Self-Hosted Deployment

Everything runs on one office server as the independent Docker Compose project
**`transport-sahayak`**. External providers are limited to **Novita** (LLM
reasoning), **Sarvam** (speech) and — since 2026-12-12, for **mapping, live
traffic, traffic-aware routing, Places and geocoding only** — **Google Maps
Platform** (§8), with the self-hosted MapLibre/OSRM/Nominatim stack as an
automatic fallback. There is no Gemini, Vertex, Google Cloud Speech/TTS,
Supabase, Vercel, Railway, Anthropic or ElevenLabs dependency.

> POC disclaimer (unchanged): nothing here dispatches real vehicles, tracks
> ambulances or receives facility acknowledgements. Dispatch is a notification
> record only; drive times are estimates assuming departure now — traffic-aware
> (Google) or road-network (OSRM fallback), always labelled (see §8).

---

## 1. Architecture

```
 browser ──HTTPS https://srv1702669.hstgr.cloud (host nginx + Let's Encrypt, §10)
         ──▶ 127.0.0.1:8091  ts-proxy (nginx)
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
| Map | Google Maps JS | **Google Maps JS + live traffic layer (2026-12-12)**; fallback MapLibre GL 6 + self-hosted PMTiles |
| Routing / ETAs | Google Routes `TRAFFIC_AWARE` | **Google Routes `TRAFFIC_AWARE` (display)** + OSRM (independent figures, fallback) |
| Geocoding | Nominatim public + Google | Google Geocoding (display) + self-hosted Nominatim (stored label, fallback) |
| POI ingestion → registry | Google Places sync | Offline OSM extraction → Aggregator registry (Google Places is on-demand display only, **never** ingested) |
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
| `secrets.env` | `NOVITA_API_KEY`, `NOVITA_BASE_URL`, `SARVAM_API_KEY`, `SARVAM_STT_MODEL`, `SARVAM_TTS_MODEL`, `NEXT_PUBLIC_GOOGLE_MAPS_BROWSER_KEY`, `NEXT_PUBLIC_GOOGLE_MAPS_MAP_ID`, `GOOGLE_MAPS_SERVER_KEY` | provided |
| `generated.env` | `APP_DB_PASSWORD`, `SIGNALS_DB_PASSWORD`, `SIGNALS_REDIS_PASSWORD`, `NOMINATIM_PASSWORD`, `SESSION_SECRET`, `WS_TICKET_SECRET`, `BACKEND_INTERNAL_TOKEN`, `EXOTEL_WS_TOKEN`, `SIGNALS_AUTH_SECRET`, `SIGNALS_PII_KEY` | generated (`openssl rand`) |
| `signals-keys.env` | `SIGNALS_AGG_ORG_ID`, `SIGNALS_API_KEY`, `SIGNALS_REGISTRY_API_KEY`, `SIGNALS_SERVICE_ORG_ID`, `SIGNALS_SERVICE_KEY` | written by `ts.sh bootstrap-signals` |

`deploy/ts.sh` passes these to Compose with `--env-file`; nothing secret is in
the repo, in images, or in `NEXT_PUBLIC_*`.

Google Maps values (see §8): the **browser key** and **Map ID** are *public by
design* — they are web build args, inlined into the client bundle, and the key is
protected by its HTTP-referrer restriction (`https://srv1702669.hstgr.cloud/*`).
The **server key** (`GOOGLE_MAPS_SERVER_KEY`) is runtime env of `ts-web` ONLY —
never a build arg, never `NEXT_PUBLIC_`, never in an image layer or a log, and
`ts-backend` does not receive it. Changing the browser key or Map ID needs a web
rebuild (`deploy/ts.sh up -d --build web`); changing the server key only a
recreate (`deploy/ts.sh up -d web`). Generate a fresh `generated.env`:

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

**Latency round 2 (2026-12-12)** — benchmark harness `transport-sahayak-bench/voice/`
(identical cached synthetic audio, real session classes, fake browser socket):

| Change (all env-switchable) | Effect |
|---|---|
| Novita keep-alive actually reused: read the stream to EOF after `[DONE]` (`NOVITA_DRAIN_AFTER_DONE_S`) + 90 s idle keep-alive (`VOICE_LLM_KEEPALIVE_S`) | before: 108/108 LLM calls opened a new TCP+TLS connection; after: 1/29 (live) |
| Speculative first LLM round started during the 0.35 s utterance-grace window, used only if the conversation is unchanged (`VOICE_LLM_PREFETCH`) | hides ~0.35 s per turn |
| Fixed, honest post-submit line ("registered… checking which services are responding… stay on the line") instead of a third LLM round (`VOICE_SUBMIT_ACK_FASTPATH`; HI/EN, not AS) | submit-ack turns ~5.6 s → 3.4–4.1 s (live) |
| Helpline/facility answers get 400 output tokens (`VOICE_HELPLINE_MAX_OUTPUT_TOKENS`) | fixes Hindi facility answers cut mid-word |
| `update_form_field` calls without `field` but with one unambiguous key (`{"casualties":"2"}`) are mapped | fixes dropped answers / 4-round loops (13 of 305 calls) |

Perceived latency (end of caller speech → first agent audio), median / p95:

| Run | Hindi | English |
|---|---|---|
| Baseline, fully live (16 calls) | 3.55 / 7.03 s (n=31) | 3.12 / 6.08 s (n=32) |
| After, fully live (4 calls only — see below) | 3.67 / 5.07 s (n=8) | 2.67 / 5.20 s (n=9) |
| Baseline, live Novita + simulated Saaras/Bulbul timings (8 calls) | 3.02 / 6.05 s (n=14) | 3.23 / 5.22 s (n=15) |
| After, same (8 calls) | 2.63 / 7.77 s (n=16) | 3.13 / 7.23 s (n=17) |
| Single-round turns (live) | 2.58 → 2.17 s | 2.62 → 2.17 s |

The after-run p95 includes two Novita primary-model timeouts (6 s → fallback),
provider variance not caused by the changes. Medians per language are within
noise at these sample sizes; the per-turn-type gains above are the reliable part.
Live stage breakdown (baseline): Saaras end-of-speech ~0.60 s after the caller
stops (+0.35 s grace), LLM 2.27 s HI / 1.75 s EN (TTFT ~1.1 s), Bulbul first chunk
~0.22 s. Endpointing was **not** tightened: a scripted 0.8–1.2 s pause already
splits callers' answers.

**Blocked: the Sarvam account ran out of credits on 2026-12-12 (HTTP 402 "No
credits available")** during this benchmark, so the full after-run and the
English end-to-end check (location denied → barge-in → briefing → call end)
could not be completed, and **the Hindi/English voicebots cannot speak or listen
until credits are added.** Nobody has listened to the new audio yet.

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

## 8. Maps, routing, geocoding — Google Maps Platform with a self-hosted fallback

Since 2026-12-12 the **primary** map experience is Google Maps Platform again
(map, real-time traffic, traffic-aware drive times, nearby-facility search with
phone numbers, addresses). The self-hosted MapLibre / OSRM / Nominatim stack is
kept, running, and used **automatically** whenever Google is disabled, capped,
failing or unconfigured. Google Cloud is used for mapping, routing, Places and
geocoding **only** — no Google AI/speech service is used (voice stays Sarvam,
reasoning stays Novita).

### 8.1 Google APIs in use

| Feature | API (SKU) | Where it is called | When |
|---|---|---|---|
| Base map + markers | Maps JavaScript API, Dynamic Maps (with the Map ID → Advanced Markers) | browser, browser key | once per page load, after a server-issued map ticket (`POST /api/maps/session`) |
| Live traffic overlay | Maps JS `TrafficLayer` (no separate SKU found) | browser | only while the user has the **Live traffic** toggle on; attached/detached, never recreates the map |
| Drive times for matching | Routes API `computeRouteMatrix`, `TRAFFIC_AWARE` (Pro, billed **per element**) | `ts-web` `/api/routes/matrix`, server key | once per incident (≤ 10 origins × 1 destination) |
| Route polylines | Routes API `computeRoutes`, `TRAFFIC_AWARE` (Pro) | `ts-web` `/api/routes/single`, server key | ≤ 2–5 per incident (top hospital, police, sim. vehicles) |
| Nearby facility search | Places API (New) Nearby Search (Pro mask: id, name, address, location, type, status, maps link) | `ts-web` `/api/places/nearby` | only on an explicit **Search this area** tap — never on pan/zoom |
| Towing search | Places API (New) Text Search (`"vehicle towing service"`, Pro mask) + name filter | same | Google has no towing place type; results without tow/recovery/crane in the name are dropped |
| Landmark search | Places API (New) Text Search (Pro mask, ≤ 5) | `ts-web` `/api/places/search` | explicit **Find** in the report form |
| Phone / hours for one facility | Place Details (Enterprise mask: phone, hours, open-now, rating) | `ts-web` `/api/places/details` | only when a Google result card is opened |
| Phone for a registry facility | Text Search **IDs only** (free) → Place Details | `ts-web` `/api/places/match` | only on an explicit **Find phone & hours on Google** tap; accepted only within 500 m |
| Address for display | Geocoding API (reverse) | `ts-web` `POST /api/geocode/reverse` | once per pin / SOS |

`TRAFFIC_AWARE` (not `TRAFFIC_AWARE_OPTIMAL`): same Pro price, but `_OPTIMAL`
caps the matrix at 100 elements and is slower; for a ≤ 10-element emergency
matrix the extra precision is not worth the added latency. `departureTime` is
omitted (= now). Every call sends an explicit `X-Goog-FieldMask`; nothing is
retried (single attempt, 8 s timeout, then the local fallback).

**ETA label (Google):** "Estimated drive time from the facility, accounting for
current traffic, assuming departure now." — never an arrival time, never
"dispatched"/"en route"; we do not track vehicles. **OSRM fallback label:**
"road-network estimate (no live traffic) — vehicle leaving now". OSRM results
are never labelled traffic-aware.

### 8.2 Keys, restrictions, Map ID

| Value | Restriction (set in Google Cloud) | Injected into |
|---|---|---|
| `NEXT_PUBLIC_GOOGLE_MAPS_BROWSER_KEY` | HTTP referrer `https://srv1702669.hstgr.cloud/*`; API restriction: Maps JavaScript API | web **build arg** (public by design) |
| `NEXT_PUBLIC_GOOGLE_MAPS_MAP_ID` | — (not secret) | web **build arg** |
| `GOOGLE_MAPS_SERVER_KEY` | IP address `187.127.173.101` (the containers egress over IPv4 via this address — the edge network has IPv6 disabled); API restriction: Routes, Places (New), Geocoding | `ts-web` **runtime env only** |

The Map ID is required for Advanced Markers; `DEMO_MAP_ID` is not used. Google's
logo and attribution are always visible (the floating panel and timeline pill
are inset above the bottom-left logo on the Google map).

If the browser key is rejected (`gm_authFailure`) or the Maps JS script fails to
load, the page switches to the local map for the rest of the browser session
(`sessionStorage ts_gmaps_failed`).

### 8.3 What Google content may be used for (and what it may not)

- **Display only, on the Google map only.** Google ETAs, polylines, place
  results, phone numbers, hours and Google addresses are shown in the UI while
  the Google map is displayed. They are **never shown on the MapLibre map**
  (Google polylines are filtered out when the page falls back).
- **Never persisted / published / spoken / sent to an LLM.** Matching computes
  an **independent OSRM figure alongside** every Google estimate; incident
  records, the event log's persisted values, dispatch alert text, the Signals
  DPG mirror, the exportable incident record, the voicebot's spoken closing
  briefing and every Novita prompt use only the OSRM / Nominatim / user-typed
  values. Calls from the Python backend (`x-internal-token`) are always served
  by OSRM. The display-only `locationDisplayLabel` is stripped before anything
  is posted to the DPG.
- **No bulk download / mirroring.** Places results live in browser memory for
  the current page only (details cached ≤ 5 min in-page). Nothing from Google is
  written to PostgreSQL, the Signals DPG or the responder registry.
- **Dispatch targets are unchanged.** Matching still ranks the registry's
  curated + OSM hospitals and police (the only valid dispatch targets — every
  dispatch action resolves a registry item by Facility ID); Google only supplies
  their traffic-aware drive time. A Google Places result is a *contact lookup*,
  never a responder: it cannot be dispatched to and is not classified as one.
- **Difference from the historical approach (until 2026-12):** the old
  `googleSync.ts` periodically pulled Google Places along the corridor and wrote
  them **into the responder registry**. That is not restored — it stored Google
  content outside Google's terms and blurred the line between "a business
  Google lists" and "a verified responder". The registry's POIs stay OSM
  (`deploy/ts.sh ingest-osm`, ODbL).
- Opening hours and ratings are Google's listing data, labelled as such — **not
  verified emergency availability**. A missing phone number is shown as "not
  listed on Google", never guessed. Phone links are click-to-call (`tel:`),
  never auto-dialled.

### 8.4 Cost controls

| Control | Where |
|---|---|
| Per-API daily + monthly caps (defaults below Google's free monthly usage caps; matrix counts **elements**) | `src/lib/server/google/config.ts`, override `GOOGLE_CAP_<API>_DAY/_MONTH` in `deploy/config/web.env` |
| Usage ledger (per UTC day, per API: requests, elements, errors; no user data) | table `google_api_usage` (migration `0002`), operator view `GET /api/maps/usage` |
| Circuit breaker: auth/billing errors → 30 min (billing opens **every** server API), quota/429 → 10 min | `usage.ts` (`GOOGLE_BREAKER_AUTH_MS`, `GOOGLE_BREAKER_QUOTA_MS`) |
| Per-IP + per-signed-in-user limits on every paid route (exceeded → local fallback, emergency flow never blocked) | `guard.ts` `allowPaid` |
| In-flight de-duplication of identical requests; client reuse of an unchanged search; details cache | `client.ts`, `GooglePlaces.tsx` |
| Bounded sizes: matrix ≤ 10 origins, Nearby ≤ 10 results / ≤ 10 km, Text ≤ 5 results, query ≤ 100 chars, body ≤ 16 KB, service area = India bbox | `config.ts`, route handlers |
| No retries; no searches on pan/zoom; Place Details only on open | everywhere |

Default caps (day / month): map loads 300 / 9 000 · Compute Routes 150 / 4 500 ·
Route Matrix elements 150 / 4 500 · Nearby 100 / 3 000 · Text 100 / 3 000 ·
Text IDs-only 300 / 9 000 · Place Details 30 / 900 · Geocoding 300 / 9 000.
Billing settings and Google-side quotas were **not** changed by this work.

### 8.5 Kill switches and rollback

| Goal | Do |
|---|---|
| Stop ALL server-side Google calls now | `GOOGLE_MAPS_ENABLED=false` in `deploy/config/web.env` → `deploy/ts.sh up -d web` (no rebuild). Map tickets also stop → every new page loads the local map. |
| Stop one API | `GOOGLE_ROUTES_ENABLED` / `GOOGLE_PLACES_ENABLED` / `GOOGLE_PLACE_DETAILS_ENABLED` / `GOOGLE_GEOCODING_ENABLED` / `GOOGLE_MAPS_JS_ENABLED` = `false`, then `deploy/ts.sh up -d web` |
| Remove Google from the bundle entirely | `NEXT_PUBLIC_MAP_PROVIDER=local deploy/ts.sh up -d --build web` (or blank the browser key) |
| Full code rollback | redeploy the previous commit: `git checkout <sha> && deploy/ts.sh up -d --build web` (migration `0002` is additive and harmless to older code) |

### 8.6 Self-hosted fallback services (kept)

- **Data:** © OpenStreetMap contributors (ODbL), shown in the fallback map's
  attribution. Extract: Geofabrik `asia/india/north-eastern-zone` (all of
  Assam). Tiles: OpenMapTiles schema, OSM Bright style (BSD-3 / CC-BY 4.0),
  Noto Sans glyphs, all served from `/map/*`.
- **OSRM** — road-network estimates at typical speeds, **no traffic**. Always
  computed (also as the independent figure behind every Google ETA).
- **Nominatim** — reverse geocoding (the persisted, independent label), forward
  landmark geocoding for phone calls and the report form's fallback search
  (`GET /api/geocode/search`). The public Nominatim endpoint is never called.
- **POIs:** refresh with `deploy/scripts/prepare-map-data.sh osm`, then `pois`,
  then `deploy/ts.sh ingest-osm`.
- **Overhead (measured 2026-12-12, idle):** `ts-osrm` ≈ 390 MiB RAM, data
  ≈ 0.9 GB; `ts-nominatim` ≈ 350 MiB RAM, DB volume ≈ 1.7 GB (no flatnode — see
  §13); tiles + map assets ≈ 0.3 GB; CPU ≈ 0 when idle. Keeping them costs well
  under 1 GB RAM and ≈ 3 GB disk and buys a working map, ETAs and addresses when
  Google is unavailable — **do not delete the mapping volumes.**

| | Google (primary) | Self-hosted fallback |
|---|---|---|
| Live traffic overlay / traffic-aware ETAs | yes | none (labelled) |
| Facility search | on demand, Places API | registry layers (OSM + curated) |
| Phone numbers | Place Details on demand | registry where present |
| Opening hours / ratings | Google listing data (not verified availability) | none |
| Addresses | Google (display) + Nominatim (stored) | Nominatim |

---

## 9. Backup, restore, rollback

**Automated, encrypted, daily** (claudeuser's crontab — the only entries in it):

```
17 2 * * *  deploy/scripts/backup-daily.sh     # encrypted backup + retention
17 3 * * 0  deploy/scripts/verify-backup.sh    # weekly restore check in scratch containers
```

`backup-daily.sh`:

1. **Disk preflight** — refuses to run unless ≥ 25 GB (`MIN_FREE_GB`) stays free
   for the other workloads on this shared server, plus 4× the last archive
   (plaintext staging + encrypted output is the peak).
2. Runs `backup.sh` (online `pg_dump -Fc` of app-db and signals-db, Redis
   snapshot, the secrets directory, MANIFEST with commit/image ids/sha256) into
   a private 0700 staging directory.
3. Encrypts it into **one file**, `transport-sahayak-backups/encrypted/transport-sahayak-<UTC>.tar.gpg`
   (GnuPG symmetric AES-256 with integrity check, 0600, plus a `.sha256`), checks
   that it decrypts, then **shreds the plaintext**.
4. **Retention** — newest 14 archives (`KEEP`), never more than 2 GB in total
   (`MAX_TOTAL_MB`). A full archive is currently ~64 KB.
5. **Reporting** — `transport-sahayak-backups/backup.log`, `LAST_STATUS`
   (`OK|FAIL <time> <reason>`) and syslog tag `transport-sahayak-backup`
   (`journalctl -t transport-sahayak-backup`). Exits non-zero on failure.

**Encryption key:** `~/.config/transport-sahayak/backup.key` (0600, created on the
first run, deliberately **excluded** from the archives). Without it the backups
cannot be decrypted. Store a copy off the server (e.g. a password manager) —
read it on the server with `cat ~/.config/transport-sahayak/backup.key`, never
paste it into chat/tickets.

**Copying backups off the server** (run from your own machine; archives are
already encrypted, so they can sit on any storage):

```bash
rsync -av --progress <ssh-user>@srv1702669.hstgr.cloud:/home/claudeuser/Yash/transport-sahayak-backups/encrypted/ ./ts-backups/
# verify + decrypt locally:
cd ts-backups && sha256sum -c transport-sahayak-<UTC>.tar.gpg.sha256
gpg --batch --pinentry-mode loopback --passphrase-file backup.key -d transport-sahayak-<UTC>.tar.gpg | tar -xf -
```

**No off-server destination is configured.** Until someone copies the archives
elsewhere (manually or with their own scheduled pull), a loss of this server
loses the backups too.

**Verify a backup** (never touches the live databases — restores into throwaway
`postgres` containers with `--network none` and tmpfs storage, compares per-table
row counts with live, removes the containers):

```bash
deploy/scripts/verify-backup.sh [encrypted/transport-sahayak-<UTC>.tar.gpg]
```

**Restore** (destructive to this project only; asks you to type `RESTORE`):

```bash
mkdir -m 700 /tmp/ts-restore && gpg --batch --pinentry-mode loopback \
  --passphrase-file ~/.config/transport-sahayak/backup.key \
  -d ../transport-sahayak-backups/encrypted/transport-sahayak-<UTC>.tar.gpg | tar -C /tmp/ts-restore -xf -
deploy/scripts/restore.sh /tmp/ts-restore/<UTC>
shred -u /tmp/ts-restore/<UTC>/* && rm -rf /tmp/ts-restore
```

It stops web and signals-api, runs `pg_restore --clean` on both databases, then
starts them again. `deploy/scripts/backup.sh` alone still produces a
**plaintext** dump directory (for ad-hoc use) — encrypt or delete it after use.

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

## 10. Public HTTPS — `https://srv1702669.hstgr.cloud`

**Public URL: https://srv1702669.hstgr.cloud** (set up 2026-12-12).

The hostname is this VPS's own Hostinger-assigned hostname: `hostnamectl` reports
`srv1702669`, its public A record and the IP's reverse PTR both resolve to
`187.127.173.101`, and no other vhost or certificate on the server used it. The
server owner approved using it (option chosen over a 6-day IP-address
certificate, which would have needed certbot ≥ 5.4, a firewall change and a
port-80 block in front of the PROD default vhost; and over a new DNS record).

```
browser ─HTTPS 443─▶ host nginx (server_name srv1702669.hstgr.cloud)
                       /exotel/  → 404 (phone line deferred; not public)
                       /ws/      → 127.0.0.1:8091 (Upgrade, 3600 s timeouts, no buffering)
                       /         → 127.0.0.1:8091
                     ─▶ ts-proxy (Docker, still bound to 127.0.0.1:8091 only)
```

| Item | Value |
|---|---|
| vhost (source of truth) | `deploy/host-nginx/transport-sahayak.conf` → installed as `/etc/nginx/sites-available/transport-sahayak` + `sites-enabled` symlink |
| Scope | `server_name srv1702669.hstgr.cloud` only. The PROD `mypoc` default vhost, `mypoc-test` (ai.ishanroy.com) and `aiplatform` files are unchanged (checksums recorded before the change). No `http2` on the listen line — in nginx 1.24 it is per address:port and would change every vhost on :443. |
| Certificate | Let's Encrypt (ECDSA), cert name `srv1702669.hstgr.cloud`, 90 days, webroot authenticator (`/var/www/transport-sahayak-acme`) so certbot never edits nginx files |
| Renewal | the existing system `certbot.timer` (twice daily); renewal config `/etc/letsencrypt/renewal/srv1702669.hstgr.cloud.conf` with deploy hook `systemctl reload nginx`. `sudo certbot renew --dry-run --cert-name srv1702669.hstgr.cloud` succeeds. |
| Firewall | unchanged — 80/443 were already open |
| Headers | `Host`, `X-Forwarded-Proto: https`, `X-Forwarded-Host`, and `X-Real-IP` / `X-Forwarded-For` **overwritten** with the real peer (repeated in every location: nginx does not inherit server-level `proxy_set_header` into a location that sets its own) |
| Real client IP | ts-proxy trusts `X-Real-IP` only from private Docker ranges (`set_real_ip_from` in `deploy/nginx/default.conf`), so per-IP rate limits are per real client |
| Logs | `/var/log/nginx/transport-sahayak.{access,error}.log`, format `ts_noquery` (path only — WS tickets in query strings are never logged); ts-proxy logs the same way |
| Response headers | HSTS (1 year), `Permissions-Policy: microphone=(self), geolocation=(self), camera=()`, nosniff, `X-Frame-Options: SAMEORIGIN` |

Browser features: mic and geolocation need a secure context — satisfied. WebSocket
URLs are derived from `window.location` (`src/lib/wsTicket.ts`), so the page uses
`wss://srv1702669.hstgr.cloud/ws/...`; no `NEXT_PUBLIC_*` URL is baked into the
bundle. Cookies get `Secure` because `X-Forwarded-Proto` is `https`; CSRF accepts
`Origin: https://srv1702669.hstgr.cloud`.

**Public-exposure guards** (credit protection): WS tickets are per-IP limited
(30/10 min) **and** deployment-wide (`WS_TICKET_GLOBAL_PER_HOUR`, default 600);
the backend caps concurrent AI sessions (`WS_MAX_CONCURRENT_SESSIONS`, 24 → close
4429 "busy") and each session's wall-clock length (`WS_MAX_SESSION_S_VOICE` 660 s,
`_DISPATCHER` 1200 s, `_CHAT` 1800 s → close 4408); standalone STT also caps one
recording at 10 min of audio. The voice dispatcher does not auto-reconnect after
4401/4408/4429.

**Re-install / change** (back up first, validate, graceful reload only):

```bash
sudo tar -czf ~/Yash/transport-sahayak-data/ingress/etc-nginx-$(date +%s).tar.gz -C /etc nginx
sudo install -m 0644 deploy/host-nginx/transport-sahayak.conf /etc/nginx/sites-available/transport-sahayak
sudo ln -sfn /etc/nginx/sites-available/transport-sahayak /etc/nginx/sites-enabled/transport-sahayak
sudo nginx -t && sudo systemctl reload nginx
```

**Rollback** (removes only this site; the certificate can stay or be deleted):

```bash
sudo rm /etc/nginx/sites-enabled/transport-sahayak && sudo nginx -t && sudo systemctl reload nginx
# optional: sudo certbot delete --cert-name srv1702669.hstgr.cloud
```

After either, check the other sites: `curl -sk -o /dev/null -w '%{http_code}' https://<server-ip>/`
(PROD default), `https://ai.ishanroy.com/` (TEST), `http://127.0.0.1:8090/` (Marine). Backups of
`/etc/nginx` taken before the change are in `../transport-sahayak-data/ingress/`.

**ts-proxy config reloads:** `deploy/nginx/` is a *directory* bind mount. If that
directory is ever re-created on the host (checkout, copy), the container keeps
the deleted (empty) inode and `nginx -s reload` loads an empty config — this took
the site down for ~30 s once. Check `docker exec ts-proxy ls /etc/nginx/conf.d`
first, or use `deploy/ts.sh up -d --no-deps --force-recreate proxy`.

---

## 11. Exotel

**Deferred.** The public vhost returns 404 for `/exotel/` so the phone-line
WebSocket is not exposed. To enable it later, remove that `location /exotel/`
block (it is then proxied like `/ws/`) — an owner-approved step. The URL would be:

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
| Python unit/regression (322 checks) | `python tests.py` | severity engine, classifier, dispatcher, chat, Exotel, WS auth, WS caps, Novita adapters, standalone-STT segmentation/ordering, voice latency paths; no network |
| Type check / build / lint | `npm run typecheck && npm run build && npx eslint` | |
| HTTP end-to-end (44 checks; `BASE=https://srv1702669.hstgr.cloud` runs it through the public ingress) | `OPERATOR_EMAIL=… OPERATOR_PASSWORD=… python3 scripts/selfhost_smoke.py` | auth, CSRF, profiles, Mitra + registry mirror, reports, routing, geocoding, Signals publish/update/dispatch, dashboard, export, WS tickets |
| Live voice | `docker cp scripts/voice_e2e.py ts-backend:/tmp/ && docker exec ts-backend python /tmp/voice_e2e.py hi-IN` (`en-IN`, `as-IN`) | full synthetic call through Sarvam + Novita |
| Live protocols | `docker cp scripts/protocol_e2e.py ts-backend:/tmp/ && docker exec ts-backend python /tmp/protocol_e2e.py all` | `/ws/chat`, `/ws/voice` (Novita STT, HI + EN), `/exotel/ws` |
| Backup restore | `deploy/scripts/verify-backup.sh` | newest encrypted archive restored into scratch containers |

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
| Everyone rate-limited together | front proxy is not setting `X-Real-IP`, or ts-proxy's `set_real_ip_from` does not cover the Docker gateway |
| Site 502/connection reset right after `nginx -s reload` in ts-proxy | stale directory bind mount (empty conf.d) — `deploy/ts.sh up -d --no-deps --force-recreate proxy` (§10) |
| Voice/chat "service is busy" / "time limit" | intentional public-exposure caps (§10); tune `WS_MAX_*` / `WS_TICKET_GLOBAL_PER_HOUR` |
| WebSocket closes 4401 | ticket expired or reused (page reload mints a new one); `WS_TICKET_SECRET` identical in web and backend |
| Voice says "technical problem" | `deploy/ts.sh logs backend \| grep -E "novita|Saaras|Bulbul"`; `[latency]` lines show per-stage timings |
| Assamese has no audio | expected until Sarvam enables Bulbul `as-IN` (log: `Bulbul as-IN unavailable (HTTP 400)`) |
| Nominatim unhealthy for hours | first import runs ≤2 h; check free disk (never enable a flatnode file for a regional import — it is sized for the planet and filled this disk once) |
| Map blank | `curl -I http://127.0.0.1:8091/map/tiles/region.pmtiles` must be 200/206; worker at `/map/maplibre-gl-worker.mjs` |
