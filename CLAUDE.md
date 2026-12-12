@AGENTS.md

# Transport Sahayak — Project Context for Claude

**What this is:** A road-accident first-response proof-of-concept for the Assam Transport Department. Honesty over impressiveness — nothing is faked.

---

## Hard Rules — never violate these

| # | Rule |
|---|------|
| 1 | **No fake real-time data presented as real.** No live ambulance GPS, no fake ETAs from invented traffic, no auto-escalation timers. Exception: a clearly-labelled **simulated** ambulance marker may animate along the actual highlighted route as a visual demo aid, as long as it is unmistakably tagged "Simulated" in the UI and never implies real vehicle tracking. |
| 2 | **Drive times are estimates assuming departure now, labelled by source.** Google Routes `TRAFFIC_AWARE` (2026-12-12) → `"Estimated drive time from the facility, accounting for current traffic, assuming departure now."`; OSRM fallback → `"… road-network estimate (no live traffic) — vehicle leaving now."` "Current traffic" ONLY for estimates that actually came from Google (`etaSource === "google_traffic"`) — never on OSRM figures, never fabricated. Never `"ambulance arriving in X."` We do not track ambulances. |
| 3 | **No phantom infrastructure.** If a feature needs field equipment that doesn't exist (GPS terminals, in-vehicle radios), don't build it. |
| 4 | **Sample data must be labelled** — in code (`"sample": true` on every record) AND in the UI (amber banner on all four synthetic layers). |
| 5 | **Dispatch alert = notification record only.** Who was notified, what was sent, when. No acknowledgement, crew status, or en-route status ever implied. |
| 6 | **The responder registry is OSM + curated only.** Registry POIs come from OpenStreetMap (offline, `deploy/osm/extract_pois.py` → `src/lib/aggregator/osmSync.ts`, Data Origin `openstreetmap`, ODbL). **Google content (Places, ETAs, polylines, Google addresses) is display-only, on the Google map only**: never written to Postgres / the DPG / the registry, never in dispatch text, the incident record export, the voicebot's speech or any Novita prompt (use the independent OSRM/Nominatim figures — `independentDurationMin`, `locationLabel`). Never restore the old Places→registry sync (`googleSync.ts`). A Google Places result is a contact lookup, never a dispatchable responder. |

---

## Tech Stack

| Concern | Choice |
|---------|--------|
| Framework | Next.js 16 App Router + TypeScript, `output: "standalone"` (Docker) |
| Styling | Tailwind CSS v4; fonts self-hosted via `@fontsource` (`next/font/local`) — no Google Fonts |
| Map | **Google Maps JS** (`@vis.gl/react-google-maps`, real Map ID, Advanced Markers, `TrafficLayer` toggle) primary; **MapLibre GL JS 6 + PMTiles** fallback. Components import ONLY the facade `src/components/map/mapkit.tsx` (dispatches via `MapProvider` to `googlemap.tsx` / `maplibre.tsx`; shared types `mapTypes.ts`); provider state `src/store/mapProviderStore.ts` (server ticket `/api/maps/session`, `gm_authFailure` → local for the session); clustering via `supercluster` (`ClusteredLayer.tsx`) |
| Google server layer | `src/lib/server/google/*` — `config` (switches/caps), `usage` (ledger `google_api_usage` + breaker), `client` (single attempt, field masks, dedup, key never logged), `routes`, `places`, `geocode`, `guard` (per-IP/user limits). Offline tests: `node scripts/google_maps_offline_test.mjs` (mocked fetch, no credits) |
| POI / responder data | **Signals DPG responder registry** (Aggregator) — sole source of ALL responder/service entities (curated + synthetic fixtures, OSM POIs, volunteers) |
| Routing / drive times | **Google Routes** `TRAFFIC_AWARE` (`/api/routes/{matrix,single}` with `provider:"google"`, only from the browser on the Google map) + **OSRM** always computed alongside as the independent/persistable figure and fallback. Backend (`x-internal-token`) calls are always OSRM |
| Geocoding | `POST /api/geocode/reverse {display:"google"}` → Google address (display) + Nominatim label (stored); `GET` = Nominatim only (voice/chat/volunteer). Landmark search: `/api/places/search` (Google) or `/api/geocode/search` (Nominatim). Never the public Nominatim endpoint |
| Voice input (standalone mic dictation) | `/ws/voice` → **Novita** speech recognition (MiniMax `asr-1.0` served by Novita, `/v3/minimax-en/v1/speech_to_text`) — server-side energy VAD cuts utterances, one file request each, finals only, in order (`severity_engine/voice_stream.py`). Incremental, NOT native streaming. Voicebots still use Saaras. |
| LLM (all tasks) | **Novita** (OpenAI-compatible) — `severity_engine/llm_reasoning.py`; per-task models, see `docs/MODEL_SELECTION.md` |
| AI severity | Python rule-first engine (`severity_engine/engine.py`) via `/api/assess`; Novita only reads free text; heuristic fallback |
| Accounts / DB | Local PostgreSQL (`db/migrations/`), backend auth `src/lib/server/auth.ts` (scrypt, `ts_session` HttpOnly cookie), CSRF in `src/proxy.ts` |
| State | Zustand — `useEventLog` (append-only), `useRoutingStore` (polylines), `useLocaleStore` (i18n) |
| i18n | Flat string map `src/i18n/strings.ts` — EN / HI / AS, session-persisted via `sessionStorage` |

---

## Self-hosted architecture (2026-12) — READ FIRST; supersedes anything below that mentions Google / Gemini / Vertex / Supabase / Vercel / Railway / ElevenLabs / Anthropic

The whole stack runs on one office server as Docker Compose project **`transport-sahayak`**
(`deploy/docker-compose.yml`, always driven through `deploy/ts.sh`, which injects secrets from
`~/.config/transport-sahayak/*.env`). Full runbook: **`SELF_HOSTED_DEPLOYMENT.md`**.

- **External providers: Novita (LLM), Sarvam (STT/TTS) and Google Maps Platform for maps/traffic/
  routing/Places/geocoding ONLY (restored 2026-12-12 — see the section below).** No Gemini / Vertex /
  Chirp / Cloud TTS / any Google AI, no Supabase, no Anthropic, no ElevenLabs — and **no other provider
  may be added as an AI fallback**. Fallback models are other Novita models.
- Containers: `ts-proxy` (nginx, `127.0.0.1:8091` — the only published port), `ts-web`, `ts-backend`,
  `ts-app-db`, `ts-signals-api`/`-db`/`-redis`, `ts-osrm`, `ts-nominatim`. Data stores and internal
  map services are on an `internal: true` network.
- **Shared server — Marine Analytics runs on :8090 (`marine-*` containers) and `mypoc*` projects exist.
  Never touch them, never prune globally, never restart the Docker daemon.** Nominatim must never use a
  flatnode file (it is planet-sized and filled this disk once).
- Browser WebSockets need a single-use HMAC ticket from `/api/ws-ticket` (`severity_engine/ws_auth.py`,
  `WS_TICKET_SECRET`); `/exotel/ws` needs `?token=EXOTEL_WS_TOKEN`; backend internal endpoints need
  `x-internal-token` (`BACKEND_INTERNAL_TOKEN`).
- **Voice: one pipeline for all three locales.** `HindiDispatcherSession` (Saaras → Novita → Bulbul) is
  the implementation; `EnglishDispatcherSession` (`dispatcher_english.py`) and
  `AssameseDispatcherSession` are data-only language subclasses (prompts, canonical questions,
  openers, speaker). Gemini Live, `english_briefing.py`, `gemini_client.py`, `google_credentials.py`
  and `elevenlabs_speech.py` are deleted. `dispatcher_live.py` keeps only the shared `DispatcherSession`
  base (tools, `DispatcherState`, `next_question`, transcript backstop, classifier overrides).
- **Assamese TTS:** Bulbul `as-IN` returns HTTP 400 on this account (beta-gated) → replies go out as
  `tts_text` (on-screen); `ASSAMESE_TTS=auto` re-probes per call. Never claim Assamese speech works
  until a live call shows audio.
- **Novita quirks:** `zai-org/glm-5.3-flash` sometimes omits `field` in `update_form_field` —
  `_tool_update_form_field` infers it from `flag_name` / `sub_type` / `text_value` (never guesses a
  bare number), and the fast path is skipped whenever any tool result is `ok: False` so the model gets
  its second round. `reasoning_effort: "none"`; a warning is logged if reasoning tokens appear.
- **Signals DPG** is pinned to upstream `a32ac2d16e07` (`deploy/signals/PIN.md` — newer upstream rejects
  the contract). Contract instance URL `http://localhost:2742` = `SIGNALS_INSTANCE_URL` = Signals
  `API_DOMAIN`; the app reaches it at `SIGNALS_API_URL=http://signals-api:2742`. Bootstrap:
  `deploy/ts.sh bootstrap-signals` (idempotent), `seed-registry`, `ingest-osm`.
- **Accounts:** Supabase is gone. `/api/auth/{signup,signin,signout,session}`, `/api/profile`,
  `/api/suraksha-mitra`; roles citizen/operator/admin, operators only via `deploy/ts.sh create-user`
  (password on stdin). `useIsOperator()` reads the server-reported role — the UI check is cosmetic,
  every operator route re-checks server-side. No historical Supabase/Signals data was migrated (no
  exports were available).
- Live tests: `scripts/voice_e2e.py`, `scripts/protocol_e2e.py` (run inside `ts-backend`),
  `scripts/selfhost_smoke.py` (HTTP, 43 checks). `python tests.py` stays network-free.

## Public deployment, STT, abuse caps, backups (2026-12-12) — READ BEFORE TOUCHING INGRESS

- **Public URL: `https://srv1702669.hstgr.cloud`** (the VPS's own Hostinger hostname, owner-approved).
  Host nginx vhost `deploy/host-nginx/transport-sahayak.conf` → `/etc/nginx/sites-available/transport-sahayak`,
  scoped by `server_name` only; Let's Encrypt cert via system certbot 2.9 **webroot**
  (`/var/www/transport-sahayak-acme`), renewed by `certbot.timer` with deploy hook `systemctl reload nginx`.
  The bare IP's 80/443 belong to the **PROD mypoc default_server** and `ai.ishanroy.com` is TEST — never
  edit those files, never add `http2` to the :443 listen (nginx 1.24: per-socket, would change them),
  never change UFW. ts-proxy stays on `127.0.0.1:8091`. `/exotel/` returns 404 publicly (deferred).
- **nginx gotchas that already bit:** (1) server-level `proxy_set_header` is NOT inherited by a location
  that sets its own — every location repeats Host/X-Real-IP/X-Forwarded-*; missing them breaks CSRF
  (origin becomes `http://127.0.0.1:8091`), Secure cookies and per-IP rate limits. (2) ts-proxy's
  `deploy/nginx` is a directory bind mount; if re-created on the host, `nginx -s reload` loads an EMPTY
  config — use `deploy/ts.sh up -d --no-deps --force-recreate proxy`.
- Real client IP: host nginx overwrites X-Real-IP/X-Forwarded-For; ts-proxy `set_real_ip_from` private
  Docker ranges. Logs use `$uri` (never query strings — WS tickets / Exotel token).
- **Credit guards for the public URL:** ticket limits per IP (30/10 min) + global
  (`WS_TICKET_GLOBAL_PER_HOUR`); backend `_run_bounded` caps concurrent AI sessions
  (`WS_MAX_CONCURRENT_SESSIONS` → close 4429) and session length (`WS_MAX_SESSION_S_*` → 4408);
  `useVoiceDispatcher.ts` never auto-reconnects on 4401/4408/4429.
- **Standalone STT = Novita only** (no Sarvam/browser fallback). GLM-ASR (`/v3/glm-asr`) is 404 on this
  account and Novita has no OpenAI `/audio/transcriptions`; MiniMax `asr-1.0` via Novita is the working
  model. Its `language` header rejects `hi` → sent only for en-IN, auto-detect otherwise. Measured live:
  final ~3.4 s after a pause (vs ~0.6 s with Saaras); English/code-mixed more accurate, Hindi slightly
  less. Client `STOP_GRACE_MS` (15 s) must stay above `VOICE_STT_FINAL_WAIT_S` (12 s).
- **Sarvam out of credits (2026-12-12):** Saaras accepts the socket, then closes it with 1003 "Credits
  exhausted"; Bulbul returns "Credits exhausted"/HTTP 402. `SaarasStream` now treats account-level closes
  as terminal (one `failed` event → spoken/on-screen STT-failure line, reconnects paused
  `SARVAM_STT_TERMINAL_BACKOFF_S`=30 s) instead of reconnecting ~10×/s. Voicebots need credits topped up
  before any live voice test; standalone STT (Novita) is unaffected.
- **Backups:** `deploy/scripts/backup-daily.sh` (cron 02:17: disk preflight ≥25 GB reserve, GPG AES-256
  single archive, plaintext shredded, keep 14 / ≤2 GB, LAST_STATUS + syslog) and `verify-backup.sh`
  (cron Sun 03:17: restores into `--network none` tmpfs scratch Postgres, compares row counts). Key:
  `~/.config/transport-sahayak/backup.key` — excluded from archives; no off-server copy is configured.

## Google Maps Platform restoration (2026-12-12) — READ BEFORE TOUCHING MAPS / ROUTING / PLACES

Full detail: `SELF_HOSTED_DEPLOYMENT.md` §8. Rules:
- **Keys:** `NEXT_PUBLIC_GOOGLE_MAPS_BROWSER_KEY` + `NEXT_PUBLIC_GOOGLE_MAPS_MAP_ID` are web **build
  args** (public, referrer-restricted). `GOOGLE_MAPS_SERVER_KEY` is **runtime env of `ts-web` only**
  (IP-restricted to 187.127.173.101) — never a build arg, never `NEXT_PUBLIC_`, never logged (geocoding
  puts it in the query string: `client.ts` logs api/status/ms only), never given to `ts-backend`.
- **Cost:** every server call goes through `googleCall` → `reserve()` (switch + breaker + day/month cap);
  every paid route also through `allowPaid` (per-IP/user). Single attempt, explicit field masks, no
  pan/zoom-triggered searches, Place Details only when a card opens. Live tests cost money — budget them.
- **Compliance:** Google values are display-only (see hard rule 6). `MatchingPanel` keeps
  `independent*` OSRM figures next to every Google ETA; `persistableEta()` / `ReportPanel`'s briefing /
  `incidentRecord.ts` / dispatch text must use those. `locationDisplayLabel` (Google address) is UI-only
  and stripped before DPG publish (`signalsPublisher.forPublish`). Google polylines/vehicles carry
  `source:"google"` and are hidden on the MapLibre map.
- **Fallback:** `GOOGLE_MAPS_ENABLED=false` (web.env, recreate web) stops all server calls and map
  tickets; `NEXT_PUBLIC_MAP_PROVIDER=local` + rebuild removes Google from the bundle. Keep OSRM,
  Nominatim and the tile volumes — they are the fallback AND the independent figures.
- Google's logo/attribution must stay visible (FloatingPanel `googleLogoClearance`, timeline pill inset).

## Voice Dispatcher — Python Backend (`app.py` + `severity_engine/`)

> **2026-12:** every locale (`en-IN`, `hi-IN`, `as-IN`) now runs the Sarvam Saaras → **Novita** → Sarvam Bulbul pipeline (`dispatcher_hindi.py` + the `dispatcher_english.py` / `dispatcher_assamese.py` language subclasses); `/ws/voice` is Saaras; `/ws/chat` is `dispatcher_chat.py` on Novita. Wherever this section says "Gemini", read "the Novita reasoning model". The English-only subsections below about **Gemini Live** (reconnects, watchdog, closing-briefing Rounds 1–6, voice matching) are **HISTORICAL** — that code is deleted; they are kept only for the lessons they record. The frontend mic-gating lesson (wait for queued playback before reopening the mic) still applies to `useVoiceDispatcher.ts`.

The FastAPI service (`ts-backend`) backs the "Voice" tab at `/ws/dispatcher?locale=`, plain STT at `/ws/voice`, text chat at `/ws/chat`, and Exotel at `/exotel/ws`.

`HindiDispatcherSession` **subclasses** `DispatcherSession` — it reuses the exact same tool handlers (`search_incident_type` with the vehicle-pair override so "कार ट्रक से टकराई" never records as Car vs. Car, `update_form_field`'s taxonomy validation, `submit_incident`'s hard-gated required fields), the same `DispatcherState`, the same deterministic `next_question` sequencing, and the same browser-facing WebSocket protocol (`ready` / `status` / `form_update` / `request_location` / `submitted` / `turn_complete` / `transcript` / binary PCM audio out). Only the audio/reasoning transport differs. **Never edit `dispatcher_live.py` (or its English system prompt) to fix a Hindi issue** — Hindi-only behavior belongs in `dispatcher_hindi.py`'s own system prompt.

Sarvam client code lives in `severity_engine/sarvam_speech.py` (raw WebSocket clients, no `sarvamai` SDK dependency — `websockets` is already a `uvicorn[standard]` transitive dep). Saaras runs with server-side VAD (`vad_signals=true`); each `{"type":"data"}` message is a **final** transcript for one detected utterance segment (no interim/partial results in this mode). Bulbul is configured for `linear16` output at 24 kHz — the same rate the frontend's Gemini-Live playback path already expects, so `useVoiceDispatcher.ts` needed no new audio-decoding path, only a Hindi-specific `playbackRate` of `1.0` (vs. Gemini Live's `0.88` slowdown, which is a Gemini-Live-specific compensation, not a general one).

If Bulbul synthesis fails mid-call, the reply is sent as a `{"type":"tts_text"}` frame and rendered as a text bubble in `DispatcherSection.tsx` instead of leaving the caller in silence — this is a documented fallback, not a bug.

### `useVoiceDispatcher.ts` must not reopen the mic until audio has actually finished PLAYING, not just finished GENERATING (English/Gemini Live)

Real reported bug (no headphones, laptop speaker): the agent classified an incident without the caller ever having spoken a word. Root cause: the frontend used to flip to `"listening"` (which is what gates the AudioWorklet's `micOpen` check and starts transmitting mic audio) the INSTANT it saw either a `"status":"listening"` event OR a bare `"turn_complete"` event (there was a second, redundant `case "turn_complete": setStatus("listening")` handler that fired unconditionally, independent of whatever the backend's own subsequent `"status"` message said). Both of those signals only mean Gemini Live finished **generating** that turn's audio server-side — they say nothing about whether the browser has finished **playing** it. Audio chunks are scheduled ahead on the Web Audio timeline (`playChunk`'s `nextStartTimeRef`), so for anything longer than a single short reply (the multi-sentence opening greeting, easily several seconds, is the worst case since it's unconditional and the very first thing that happens), there's a real window where the mic reopens while the agent's own voice is still audibly coming out of the speaker. Without headphones, the browser's built-in `echoCancellation` doesn't reliably suppress open-air speaker-to-mic bleed, so that tail of self-audio gets transmitted back into the SAME Gemini Live session — which is reactive (responds to whatever audio it receives) — and it reacted to hearing itself as if the caller had just described an incident.

Fixed in `useVoiceDispatcher.ts`'s `"status"` handler: the transition to `"listening"` specifically is now delayed by however much audio is still scheduled in the playback queue (`nextStartTimeRef.current - ctx.currentTime`, the same calculation already used for the `"call_complete"` drain-wait) plus a 250ms margin, guarded by a `statusSeqRef` sequence counter so a newer status (e.g. the very next turn already starting to speak) correctly supersedes and skips a now-stale pending mic-open rather than forcing it anyway. The redundant unconditional `turn_complete` → `"listening"` handler was removed entirely — every real `turn_complete` on the backend (`dispatcher_live.py`) is already followed by an explicit `"status"` message (`"listening"`, or `"thinking"` post-submission — see below) or a `"call_complete"`, so the frontend no longer needs (and should not have) its own independent fallback that ignores what the backend actually said. **If you touch `useVoiceDispatcher.ts`'s status handling again: never gate mic-open on a signal that only reflects server-side generation completion — always wait out whatever's still queued in `nextStartTimeRef`.** Hindi (`dispatcher_hindi.py`) was never at risk of this specific failure mode: its own `_speak_or_fallback` already computes and waits out the real TTS playback duration server-side (`playback_ends`) before ever telling the frontend to re-enter listening, so its status transitions are already synced to actual audio completion, not generation completion.

### English reconnect resilience — `_MAX_RECONNECTS` / `_RECONNECT_BACKOFF_S` (`dispatcher_live.py`)  — HISTORICAL (Gemini Live, removed 2026-12)

Real reported bug: a live call hit `"The voice service hit a technical problem. Please end the call and try again."` — the reconnect loop in `run()` exhausted its budget and gave up. **Investigated live against this project's real Vertex credentials (2026-07) and found no reproducible code regression**: 5 rapid-fire Gemini Live sessions connected and responded correctly in a row (ruling out a project-level quota/outage at the time of investigation), and extensive fuzzing of every code path a live session touches — the transcript backstop, `_classify_incident_text`, the post-submission briefing state machine, 200+ steps of randomized incremental transcript growth, 25 hand-picked edge-case fragments (empty, single-char, artifacts, very long, mixed-script) — turned up zero exceptions. This matches the class of issue the reconnect loop already exists for and documents in its own comment ("Google-side session limits, transient stream failures"), not a new one introduced by recent changes.

Since the cause couldn't be pinned to a specific bug, the fix is resilience, not a targeted patch: `_MAX_RECONNECTS` raised from 2 to 4 (3 total attempts → 5), and the flat 1.0s reconnect sleep replaced with exponential backoff (`_RECONNECT_BACKOFF_S = (1.0, 2.0, 4.0, 8.0)`, capped at the last entry) — mirroring the shape `RECONNECT_DELAYS_MS` already uses on the frontend for its own, separate reconnect layer (browser↔backend WebSocket, distinct from this backend↔Gemini-Live reconnect). A transient multi-second hiccup now has meaningfully more real time to clear before the call gives up. If this recurs even with the larger budget, the next actionable step is pulling Railway's live logs at the time of failure (`logger.exception("Gemini Live session failed to start/run")` / `logger.warning("Watchdog: nudge did not revive the session...")`) for the ACTUAL exception — nothing further can be diagnosed offline without them.

### Watchdog nudge racing the model's own in-flight response — `_tool_activity_at` (`dispatcher_live.py`)  — HISTORICAL (Gemini Live, removed 2026-12)

Real reported bug: Gemini Live asked the same question twice / repeated its own speech, during the live CONVERSATION phase (before submission) — a different failure mode from the post-submission briefing bugs documented elsewhere in this file. Root cause, found via focused investigation: `_watchdog`'s response-timeout branch only tracked `_model_last_spoke` (audio-only, **deliberately** — a caller left hanging behind silent tool churn with no spoken reply must still eventually get nudged, "never leave the user without a spoken reply") and `_caller_last_spoke`. A caller statement needing several sequential tool calls (e.g. `search_incident_type` followed by more than one `update_form_field` call for a multi-fact statement) plus real network/Vertex round-trip latency could take long enough to exceed `_RESPONSE_TIMEOUT_S` (12s) **while the model's real response to that statement was still in flight** — `_model_last_spoke` hadn't moved yet because no audio had arrived, but the model wasn't idle, it was actively working. The watchdog would then inject a synthetic `"(The caller is still waiting for your reply. Respond to their last statement now.)"` turn into the SAME live session. Gemini Live is reactive to whatever turns it receives, so this produced a genuine second, overlapping response to one caller statement — the nudge text itself naturally makes the model re-ask whatever it was already mid-way through asking, which is exactly "asks the same question twice."

Fixed with `_tool_activity_at`, a timestamp updated on every individual tool-call receipt (before AND after each call in a multi-call turn, so a slow multi-tool-call turn keeps extending the grace window as it makes genuine progress, not just once at the start) — kept **separate** from `_model_last_spoke`, which must keep meaning "the model actually spoke" for the pre-existing safety net to still work. The watchdog's `waiting_since` for the response-timeout branch is now `max(self._caller_last_spoke, self._tool_activity_at)`: ongoing tool-call activity keeps resetting the clock (no more premature nudge mid-flight), but a session with NO activity of any kind (no tool calls, no speech) for the full timeout still gets nudged/reconnected exactly as before — the fix narrows the false-positive window without weakening the genuine-hang detection it exists for. Regression-tested in `tests.py` with a real (not mocked-away) `asyncio.sleep`-driven watchdog loop: one test drives repeated tool-call activity for longer than the (shrunk-for-speed) timeout and asserts zero nudges were sent; a second asserts genuine silence still triggers a nudge. Both were verified to actually exercise the watchdog's real timeout branch (an earlier draft of the first test set `caller_last_spoke == model_last_spoke`, which trivially skipped the branch entirely and would have "passed" for the wrong reason) and to genuinely fail without the fix applied (confirmed by temporarily reverting the fix and re-running).

### Post-submission closing briefing  — HISTORICAL (Gemini Live, removed 2026-12)

The call no longer ends at `submit_incident`. Flow: the backend sends `submitted` as before (frontend runs its EXISTING assess + MatchingPanel flow untouched) → `ReportPanel.tsx` reads the resulting `ROUTE_ESTIMATED` / `HOSPITAL_MATCHED` event-log entries (the exact numbers the dashboard cards display — **nothing recomputed, no new API call**) and sends them back over the still-open dispatcher WS as one `{"type":"dispatch_update","services":{ambulance|fire|towing|hospital|police}}` frame (debounced 2.5s in an effect) → the backend delivers the closing content — responder ETAs → SOP safety guidance → follow-up-call script → goodbye — then sends `{"type":"call_complete"}`, on which the frontend ends the call after draining queued playback.

**All briefing CONTENT is still built deterministically in `dispatch_briefing.py`** (shared by both pipelines, unchanged by the 2026-07 redesign below): SOP selection is rule-first from `DispatcherState` flags (bleeding → fire → unconscious/not-breathing → trapped → hazmat, max 3 specific + the general stay-calm line — the model chooses HOW to say them, never WHICH); Hindi ETA minutes are pre-rendered as words ("छब्बीस मिनट") because Bulbul reads bare digits unreliably; the closing/follow-up script lines are fixed per language. The model is instructed to use names/numbers verbatim, always as **estimates** ("approximately/लगभग"), services as **notified** — never "dispatched and tracked" (hard rules 1/2/5).

**How English DELIVERS that content has changed completely (2026-07) — Gemini Live no longer speaks the briefing at all.** History, condensed (previously documented here in far more detail — see git history if the blow-by-blow matters again):
- **Rounds 1–3**: every "the agent stops partway through the briefing" report was treated as a Gemini Live native-audio GENERATION problem, and fixed by shortening turns — one combined turn → 3 segments → 10-14 one-line micro-turns. Each fix bought a little more content, never a full fix.
- **Round 4**: a full lifecycle audit found the ACTUAL cause was never generation length — `_run_live_session` returned `"ended"` whenever `state.submitted` was true, making the reconnect/backoff machinery unreachable for the entire post-submission phase, so ANY Gemini Live session death mid-briefing (connection limits, `GoAway`, transient failures — likeliest at the END of a long call) silently ended the call regardless of segmentation. Fixed the lifecycle bug (a session death now reconnects and resumes) — see `_live_phase_done` below for the current shape of that fix.
- **Round 5**: with the lifecycle bug fixed, segmentation no longer bought any real safety (only ~29s of extra latency), so it was deleted and English went back to one combined Gemini Live turn.
- **Round 6 (2026-07, current) — the delivery mechanism itself was replaced.** Rather than continuing to rely on Gemini Live's native-audio generation for the briefing at all (even a single turn still depends on Gemini Live's own reliability, which this whole saga was about), the closing briefing was moved OUT of Gemini Live entirely: Gemini Live's job now ends at one short acknowledgment right after `submit_incident` ("your report has been submitted successfully — stay on the line" — see the system instruction's AFTER SUBMISSION section and `_tool_submit_incident`'s `next_step`), and everything after that is generated as plain text by **Gemini Flash** (`generate_content`, a single batch call) and spoken by **Google Cloud Text-to-Speech** (batch synthesis) — see `severity_engine/english_briefing.py`. Neither of those is a live, per-turn audio-generation call, so neither carries any of Rounds 1–5's native-audio generation-length or session-lifecycle risk: a batch text call and a batch TTS call each either return a complete result or raise — there is no "half-delivered" state for a stall timer to catch, which is why the stall-failsafe/segment-resume machinery from Round 4/5 was deleted outright rather than adapted.

**`severity_engine/english_briefing.py` (new file, English-only, Hindi does not import from it):**
- **The briefing has exactly 10 mandatory sections, in this exact order, and Gemini Flash is never trusted alone to include all of them** — real reported bug: the spoken briefing was sometimes incomplete (a section silently missing). Two separate fixes, both English-only:
  1. `dispatch_briefing.py`'s `_responder_facts_en` (sections 2–6: ambulance/fire/towing/nearest trauma centre/nearest police station) used to silently OMIT a section if that service's data was missing from `dispatch_update` — now it ALWAYS returns exactly 5 lines, real data or an explicit "currently unavailable" line, never a gap. `_CLOSING_EN` (sections 8–9–10) was trimmed from an earlier 6-line form that had a redundant leading confirmation + "you may disconnect" positioned BEFORE the follow-up/callback instructions (backwards order) — now exactly 3 lines (two-hour follow-up, callback-if-missed, polite close). Both changes are scoped to the English-only constants/functions; `_responder_facts_hi`/`_CLOSING_HI` (Hindi) are untouched.
  2. `generate_dispatch_script` no longer accepts Flash's output on faith. `_required_anchors(state, services)` builds required-substring GROUPS — one per section (submission confirmation, each of the 5 responder facts, each selected SOP, "two hours", "helpline") — and `_script_covers_all_sections` verifies every group is fully present (case-insensitive) in Flash's returned text. If ANY section is missing, Flash's entire output is discarded — never patched or merged — in favor of the fully deterministic `_fallback_script`. Groups (not flat per-section strings) matter specifically for the multi-missing-service case: pairing each unavailable service's own label with "unavailable" (e.g. `["fire", "unavailable"]`) stops Flash mentioning "unavailable" once, generically, from satisfying every missing service's check at once.
  - `_build_flash_prompt` explicitly asks for an opening submission-confirmation sentence (Part 1) and structures the remaining 3 parts (responder facts / SOPs / closing) with an explicit self-check instruction — but this is a strong nudge, not the enforcement mechanism; verification above is.
  - Falls back to the deterministic script (same facts/SOPs/closing, just joined directly, always complete by construction) if Flash fails, times out, returns nothing usable, or fails the section-coverage check — the caller is never left with silence or an incomplete briefing. Model: `ENGLISH_BRIEFING_TEXT_MODEL` (default `gemini-2.5-flash`); timeout `ENGLISH_BRIEFING_FLASH_TIMEOUT_S` (default 8s); `ENGLISH_BRIEFING_FLASH_MAX_TOKENS` (default 800).
- `synthesize_speech(text)` — Google Cloud Text-to-Speech, one batch `synthesize_speech` call, `AudioEncoding.LINEAR16` at 24kHz mono, with the WAV header explicitly parsed and stripped via the stdlib `wave` module (`_extract_pcm_from_wav`) before handing raw PCM16 to the frontend — the SAME rate `useVoiceDispatcher.ts`'s `PLAYBACK_SAMPLE_RATE` already expects, so the existing Gemini-Live-built playback path needed no new audio-decoding logic. `_extract_pcm_from_wav` also verifies the parsed WAV is mono/16-bit/24kHz and raises if not, rather than handing the frontend audio it can't safely play. **Originally used `AudioEncoding.PCM`** (its own proto docstring claims headerless output) — **real reported bug: a live call produced loud static with no intelligible speech**, the classic symptom of the frontend's raw-`Int16Array` playback path misinterpreting bytes that weren't actually headerless 16-bit PCM (the docstring's claim didn't hold up against the real API for this project, or the batch RPC doesn't honor `PCM` the same way). Switched to `LINEAR16` — decades-established, universally supported, unambiguously WAV-wrapped — and now parses that wrapper explicitly instead of assuming a header shape away. **If static/noise is ever reported again**, don't just re-guess the encoding: the Stage 7/8 logs report the exact audio byte count and computed duration, and `_extract_pcm_from_wav`'s own validation will now raise (surfacing as the `tts_text` fallback, not silent noise) if the channel count/sample width/frame rate don't match — check those log lines and exception first. Deterministic SSML wrapping (`_to_ssml`) inserts a pause between sentences — the LLM is never asked to produce SSML itself, matching this project's rule-first pattern.

**Voice/accent matching — three rounds, real reported bugs each time (read before touching either voice constant again):**
1. The conversation (Gemini Live) and the closing briefing (this TTS) used to sound like two different people. Gemini Live was pinned to native-audio voice `Charon` (MALE, "Informative") instead of an unset, undocumented, can-change-anytime API default (confirmed via a Google developer forum thread the default isn't guaranteed stable). `ENGLISH_TTS_VOICE_NAME` was set to the identically-named `en-IN-Chirp3-HD-Charon` (Chirp 3 HD and Gemini Live's native-audio voices are the same underlying named voice models — closest achievable cross-engine match).
2. **That broke the closing briefing entirely (silent, no audio)** — Chirp3-HD is a newer/preview voice tier not guaranteed enabled for every Google Cloud project; its availability here was flagged as unverified at the time but shipped as the default anyway. `synthesize_speech`'s error handling worked correctly (falls back to `tts_text` on-screen text rather than crashing), but "no audio played" looks identical whether the code is broken or the voice is unavailable. Reverted to `en-IN-Neural2-B` (MALE, matching Charon's gender, proven-available Neural2 tier).
3. **Per explicit user request: switched to FEMALE voices, and matched the accent to Gemini Live's own observed USA/American accent** (the user independently confirmed live that Gemini Live already sounds American regardless of `language_code` staying `en-IN` — that field tunes speech recognition for real Indian-accented callers, not the output voice's accent, so it was deliberately left unchanged). Gemini Live → `Sulafat` (FEMALE, "Warm" — confirmed via this project's own earlier live doc research; best tone match among confirmed-FEMALE voices for "calm, warm, serious, never upbeat"). TTS → `en-US-Neural2-C` (FEMALE, `en-US` locale for the accent match, same proven-available Neural2 tier as before — re-verified live against Google's current voice-list docs specifically for this change, not memory, given lesson #2 above). `ENGLISH_TTS_LANGUAGE_CODE` changed from `en-IN` to `en-US` alongside the voice ID, since Google Cloud TTS voice IDs and their accent are locale-tied (unlike Gemini Live's `language_code`).

Env vars: `GEMINI_LIVE_VOICE_NAME` (default `Sulafat`), `ENGLISH_TTS_VOICE_NAME` (default `en-US-Neural2-C`), `ENGLISH_TTS_LANGUAGE_CODE` (default `en-US`). Never re-promote an unconfirmed voice ID to either default without live verification first — this project has shipped two wrong voice defaults in a row already. `ENGLISH_TTS_SPEAKING_RATE` / `ENGLISH_TTS_PITCH` / `ENGLISH_TTS_TIMEOUT_S` (default 1.0 / 0.0 / 10s) are also configurable. Raises `EnglishTTSError` on any failure, including a malformed/unexpected WAV payload.
- Requires the Cloud Text-to-Speech API enabled for this project's service account (separate toggle from Vertex AI/Gemini in the Cloud console — confirmed enabled on `trans-sahayak` via `gcloud services enable texttospeech.googleapis.com` as of this fix). Also requires `google-cloud-texttospeech>=2.16` actually deployed (added to `requirements.txt` — a Railway redeploy is required to pick it up; since `dispatcher_live.py` imports from `english_briefing.py` at module load time, a missing dependency would break the entire English dispatcher on boot, not just the briefing phase). Voice name validity and IAM role coverage for the service account were not independently re-verified after the encoding fix above — if Stage 7 logs show the TTS request succeeding but something still sounds wrong, re-check those before assuming another encoding issue.

**`dispatcher_live.py`'s post-submission lifecycle (current shape):**
- `_live_phase_done` and `_call_over` are deliberately two different flags (see `DispatcherSession.__init__`'s comment): `_live_phase_done` means "Gemini Live's job in this call is over" — set the instant `_end_conversation_and_deliver_briefing` intentionally closes the Gemini Live session (right after the post-submit ack), and checked by `_run_live_session`/`_pump_gemini_to_client` instead of the old `_call_over` so closing Gemini Live early is never mistaken for the whole call being over. `_call_over` means "the ENTIRE call is over" — set only once the Flash+TTS briefing has actually been delivered (or the TTS-failure text fallback has), or the browser disconnected.
- `_end_conversation_and_deliver_briefing` (spawned on the ack turn's `turn_complete`): waits for `dispatch_update` (`DISPATCH_BRIEFING_WAIT_S`, unchanged, still 30s default) → sets `_live_phase_done = True` and closes the Gemini Live session (freeing it immediately rather than holding it open through the Flash+TTS work) → calls `generate_dispatch_script` then `synthesize_speech` → sends the resulting PCM as chunked binary WS frames (`_send_audio_chunks`, 8KB chunks — same frame shape Gemini Live's own audio always used, so the frontend's existing `playChunk`/`call_complete`-drain logic needed zero changes) → sends `call_complete`. On a TTS failure, sends `{"type":"tts_text","text":script}` instead — reusing the EXACT SAME fallback event type Hindi's Bulbul-failure handling already established — then `call_complete`.
- `run()` must AWAIT `_end_conversation_and_deliver_briefing` to completion when Gemini Live's phase ends but the browser is still connected (NOT cancel it — an earlier draft's `finally` block cancelled every background task unconditionally, which would have killed the Flash/TTS work the instant Gemini Live closed, since that closing is what makes `_run_live_session` return `"ended"` in the first place). It's only cancelled if the browser has actually disconnected (`_client_task` done) by that point — no reason to keep generating/speaking a briefing to no one.
- `_reconnect_kickoff`'s post-submission branch is now trivial: Gemini Live has exactly one thing left to ever say (the short ack), so a session death in this phase always just means "that one line wasn't confirmed delivered yet" — the kickoff is always the same short holding line, never a resume of any further content (the briefing itself lives entirely outside Gemini Live now).
- **Frontend**: a new `"briefing"` status (`useVoiceDispatcher.ts` / `DispatcherSection.tsx`, label "Emergency briefing…") drives the UI while the Flash+TTS audio plays — mic stays gated closed the same way `"thinking"` already did (the `micOpen` check never included `"briefing"`), so no separate change was needed to keep the mic closed or to prevent barge-in during playback. Playback-started/completed and WS-close/backend-error events are now logged via `console.info`/`console.error` with a `[dispatcher]` prefix for diagnosis, since backend logs can only ever describe what was *sent*, not what the browser actually *played*.
- **Hindi (`dispatcher_hindi.py`, `build_briefing_instruction`) is completely untouched by all of Round 6** — confirmed zero diff. It never had the Gemini-Live-audio risk this whole saga was about (its briefing text is generated up front by plain `generate_content`, then handed to Bulbul TTS as one already-complete string with its own internal chunked streaming), so it never needed the Flash+TTS redesign either — it already *was* "generate text, then speak it with a separate TTS engine," just with Sarvam Bulbul instead of Google Cloud TTS.
- Regression tests in `tests.py`: `english_briefing.py`'s Flash-script generation (success, exception fallback, empty-response fallback) and TTS synthesis (success, failure → `EnglishTTSError`, empty-audio → `EnglishTTSError`) with mocked clients (no live API calls in the test suite); `dispatcher_live.py`'s `_live_phase_done`/`_call_over` decoupling (session death before the ack is confirmed → reconnect; after `_live_phase_done` → ended); the ack-turn mic-stays-closed behavior; the full handoff happy path (closes Gemini Live, sends chunked audio, ends the call) and its TTS-failure fallback; and `run()`'s await-vs-cancel behavior for the handoff task depending on whether the caller is still connected.

**Still true, unaffected by Round 6:**
- **Hindi**: `_deliver_dispatch_briefing` runs after the main run() loop exits on `submitted`, using the same `_agent_turn` machinery with a briefing-only gen config (`_BRIEFING_MAX_OUTPUT_TOKENS = 1200` — the normal 300 ceiling would truncate this one genuinely long turn). Hindi's failure mode for this is token-truncation rather than audio-cutoff (Bulbul TTS speaks a complete, already-fully-generated text with a duration-aware playback wait), so it only ever needed a generous enough ceiling, not a stall-based fix.
- **If `dispatch_update` never arrives** (matching failed, duplicate dialog stalls it, old frontend), the briefing honestly says services have been notified and **skips ETAs entirely — never invents a number** (both `english_briefing.py`'s fallback and Flash's own prompt enforce this). If the browser never gets `call_complete` (old backend), a post-submission socket close is treated as a normal call end, not a reconnectable drop (`submittedRef` in `useVoiceDispatcher.ts`).
- Announcement phrasing deliberately softened from "has been dispatched" to "has been notified — responds from [location], estimated arrival approximately N minutes" to stay inside hard rules 2 and 5; the spoken "our team will contact you within two hours" follow-up promise is per explicit user spec.
- **WebSocket keepalive** (`_keepalive` / `_KEEPALIVE_INTERVAL_S`, shared by both dispatchers, default 10s) is unchanged and still needed: the post-submission phase still has genuinely idle multi-second stretches with zero bytes on the wire (waiting on `dispatch_update`, and now waiting on Flash+TTS latency instead of inter-segment Gemini Live generation latency) that a proxy's idle-connection timeout could otherwise close out from under the call.

`severity_engine/local_extract.py`'s hazard-phrase lexicon includes Hindi phrases; its tokenizer must stay Devanagari-aware (`[ऀ-ॿ]+`) so Hindi negation markers (नहीं, मत, बुझ...) actually suppress false-positive hazard flags — this broke silently once already ("आग नहीं लगी" was setting Fire=true) because the tokenizer only matched `[a-z0-9]+`.

**Incident type has the same transcript backstop flags/counts have** (`_apply_local_signals_from_transcript` in `dispatcher_live.py`, shared by both languages). Real reported bug this closed: the caller described a car-on-car collision, the model recorded the *description* but never called `search_incident_type`, then asked "what kind of incident was it?" — hazard flags and counts were protected against exactly this model-forgetting by the rule-first transcript backstop, incident type was not. The backstop runs the caller's own accumulated words through `_classify_incident_text` (the SAME deterministic path the search tool uses: keyword/TF-IDF classifier + vehicle-pair + same-type-collision overrides) and applies only a CONFIDENT match, only while no type is recorded yet — the model can still correct it via `search_incident_categories` + `update_form_field`. Additionally, when either vehicle override fires, the caller has by definition named two vehicles, so `vehiclesInvolved=2` is recorded too (`impliedVehicleCount` — set whenever the deterministic evidence holds, NOT only when the override had to change the subtype, and never overwriting a count the caller already gave) — without this the agent asked "कुल कितनी गाड़ियाँ?" right after the caller said "मेरी कार दूसरी कार से टकरा गई", which reads as not having listened.

### `hindi_glossary.json` must cover common loanwords, not just "pure" Hindi vocabulary

Real reported bug: a Hindi caller who said "मेरी कार किसी दूसरी कार से टकरा गई" (my car collided with another car — using कार, the everyday English loanword, exactly as the Hindi system prompt itself explicitly says is natural and welcome) got asked to clarify the incident type instead of it being inferred, even though `search_incident_type` runs automatically on a confident match. Root cause: `_translate_hindi()`'s tokenizer only captures `[a-z0-9]+` after normalization, and **कार was never in the glossary** (only गाड़ी and वाहन mapped to "car") — so the Devanagari "कार" tokens were silently dropped entirely, leaving zero vehicle-type signal for the classifier and misclassifying it as an unrelated record (confirmed live: `classify()` fell to `"Pedestrian Strike – Hit and Run"` at confidence 0.45, below the 0.6 acceptance floor, hence `lowConfidence=True` and the agent asking the caller instead of auto-applying). Fixed by adding कार/कारें/कारों → "car" (this file is the single shared source for both `classifier.py` and `src/lib/incidentClassifier.ts`, so one fix covers both), plus standalone ऑटो → "auto" (same bug class — ऑटो alone, as opposed to the already-covered "ऑटो रिक्शा", was also being dropped). When adding a new glossary entry, check ordering doesn't collide with an existing longer phrase (सरकार containing कार is the standing regression test — `tests.py` — never let a short addition false-match inside a longer unrelated word) and re-run `tests.py`.

**Symptom words must never determine incident TYPE** (`_STOP` in `classifier.py`, mirrored in `incidentClassifier.ts`). Real reported bug: the caller answered the injuries question with "चार लोग घायल हैं" (four people injured), and the incident got classified as **"Injured Wild Animal on Road – Active Rescue" at confidence 0.87** — घायल/चोट/जख्मी all glossary-map to "injured", that was the only scoring token, and that record is the only subType containing it, so the ratio-based confidence formula was maximally confident about a maximally wrong answer. Symptoms describe the *aftermath* of any incident, never *which* incident — so injured/injury/casualty/hurt/wounded (and, since 2026-12-12, blood/bleeding/bleed — "bahut blood aa raha hai" was confidently "Diabetic Hypoglycaemic Episode") are stopwords now (casualty COUNTS flow through `local_extract`/`update_form_field` into severity, not type). All 5 records containing these words stay findable via their real distinguishing tokens (verified against the corpus: wild/animal/rescue, mass/event, school/bus/child, fog/visibility). Combined with the transcript backstop above, the worst case for a symptom-only utterance is now "type stays unset, agent asks what happened" — never a confident wrong record.

**The glossary fix alone wasn't enough** — reported again live after the fix shipped, same phrasing family. Root cause #2, in `classifier.classify()` itself: `"Car vs. Car Collision"`'s cause text is deliberately keyword-stuffed with "car" ("Two cars collide collided / car to car crash / another car / car hit car / ... / car accident"), so it out-scores every other record whenever "car" appears at all — but plenty of real Hindi phrasings for a car-vs-car collision still don't cross the acceptance thresholds (`top >= 4 and confidence >= 0.45`, or `top >= 2 and confidence >= 0.6`) depending on exactly which collision verb the caller used and how the TF-IDF/token-overlap math shakes out for that specific sentence — fuzzy scoring over natural language is never going to be 100% reliable for an unambiguous case that shouldn't need fuzzy scoring at all. Fixed with a second deterministic override in `dispatcher_live.py`, alongside the existing two-distinct-vehicle-type override (`_find_vehicle_pair_subtype`): `_vehicle_type_mention_counts()` counts raw (non-deduped) alias mentions per canonical vehicle type — telling "car ... car" (named twice) apart from a single passing mention ("my car broke down") that `_mentioned_vehicle_types`'s set-based dedup can't distinguish — and when some type is named twice *alongside* a collision verb (`_mentions_collision`, English + Hindi roots: collision/collided/crash/struck/rammed/hit, टक्कर/टकरा/भिड़ंत/ठोक) and the taxonomy has an "X vs. X" record for that type (`_find_same_type_subtype` — generic, checks the type's own subtype pattern matching *twice* within a subType string, so it needs no hardcoded record names and correctly no-ops for types with no same-type record, e.g. auto-rickshaw), that record wins outright at confidence 0.9, bypassing `classify()`'s fuzzy scoring entirely for this case. Applies to both languages (English's `DispatcherSession._tool_search_incident_type` is inherited byte-for-byte by Hindi's `HindiDispatcherSession`). **While testing this**, found (but deliberately did NOT fix, out of scope for what was asked) that `classify()` on its own already misclassifies plain single-car mentions with no collision language at all (e.g. "मेरी कार खराब हो गई" / "my car broke down" → `Car vs. Car Collision` at 0.52 confidence, `lowConfidence=False`) — same keyword-stuffing root cause, reproduces identically in English and predates both of today's fixes (not something either change introduced); the new same-type override's collision-verb guard correctly stays silent for it, so it doesn't make that pre-existing issue worse, but it also doesn't fix it. Regression tests for all of this live in `tests.py` alongside the existing vehicle-pair tests.

### Hindi dispatcher: latency, empathy, and barge-in (`dispatcher_hindi.py`)

- **Per-turn latency is logged**, not guessed at — every turn logs one `[latency] gemini_r0=...ms tts_first_chunk=...ms turn_total=...ms` line (toggle: `HINDI_LATENCY_LOG=false`; a `single_round=0ms` entry marks the fast path below). Re-measured live 2026-07 on this project's real Vertex credentials: `gemini-2.5-flash` now costs **~1.1–1.4s median per call (max ~3s)** — better than the ~2.2–2.8s recorded earlier, so re-measure before reasoning from old numbers. `thinking_budget=0` is confirmed honored (`thoughts_token_count=None` in usage metadata) — "thinking" time is round-trip + generation, not hidden reasoning tokens. The one **deterministic, guaranteed** win is `_UTTERANCE_GRACE_S` (1.0s → 0.45s) — a fixed tax cut from every single turn. Don't assume prompt-shrinking reduces latency without measuring; it didn't here.
- **Faster models: re-benchmarked live 2026-07 and still not viable.** `gemini-2.5-flash-lite` on the exact production workload (same system prompt/tools/config, multi-round tool flow): only ~0.3s faster per call and **3 of 4 runs returned empty `candidate.content.parts`** at the tool round, most runs skipped tool calls entirely, and the scripted opening came out wrong — re-rejected on reliability, same verdict as the original test. `gemini-2.0-flash-lite` and every Gemini-3-generation name probed: **404 on this project/region**. Don't re-litigate model choice without a fresh live benchmark (`classifier`-style harness in project history) showing reliability, not just speed.
- **The single-round fast path is how "thinking" time was actually halved** (2026-07). A tool-using turn used to cost TWO sequential Gemini round trips: round 0 decides tool calls, round 1 — after tool results reveal the deterministic `next_question` — writes the spoken reply. But round 1 wasn't deciding anything except the acknowledgment: the next question's *topic* is deterministic (`_compute_still_missing`) and its Hindi *wording* was already mandated by the prompt's phrasing glossary. Now the prompt has the model write its short, question-free empathetic ack **together with** the tool calls, and `_compose_single_round_reply` appends the canonical question for whatever `next_question` comes out of the tool results — in code. This is MORE deterministic than the two-round design, not less (the appended question structurally cannot wander off-list, re-ask something answered, or skip ahead — the exact regressions the earlier "next_question" work existed to prevent). Guards, all falling back to the normal second round: only `search_incident_type`/`update_form_field` ran (anything else has a result the model must read — submit's script, category browsing, location); ack is non-empty and contains no `?` (never double-question); `next_question` exists (None = summarize-and-confirm stage, which genuinely needs the model) and has a canonical phrasing in `_CANONICAL_QUESTIONS` (coverage over every `REQUIRED_FIELDS` hint is asserted in `tests.py`). The composed reply is mirrored into `_history` as a model turn so later turns see the question as asked. **Verified with live simulated end-to-end conversations** (real Gemini + real tools, fake websocket): fast path fired on all ordinary form-filling turns at ~1.0–1.6s total Gemini time (vs ~2.1–3.4s two-round), confirm/submit turns correctly fell back, question order stayed exactly casualties → trapped → fire → confirm.
- **Bulbul pre-connect overlaps TTS connect time with reasoning**: `_agent_turn` fires `ensure_open()` (new, lock-guarded, in `sarvam_speech.py`) as a background task before calling Gemini, so the TLS+config handshake happens during thinking instead of adding to time-to-first-audio — matters on the first turn and after a barge-in tore the socket down (`cancel_current`). Deliberately never cancelled mid-handshake (could strand a half-configured socket); `speak()` just waits on the same lock.
- **Barge-in (interrupting the agent's own reply) has exactly ONE reader of `SaarasStream`'s events at any moment** — `_speak_or_fallback` polls for interruption inline, in the same coroutine that streams TTS audio, rather than via a separate concurrent watcher task. An earlier two-task design (`_play_reply` + a separate `_watch_for_bargein` task both calling `get_event()`) had a real, empirically-confirmed race: whichever task "lost" the `asyncio.wait(FIRST_COMPLETED)` race had often *already* dequeued a real caller event as a side effect before being cancelled, silently corrupting or destroying the caller's next utterance. `get_event()` is a single-consumer read (like `Queue.get()`) — never give it two independent concurrent callers. If touching barge-in again, keep it to one reader.
- Barge-in arms relative to when audio actually **starts playing** (the first real TTS chunk), not to when `_speak_or_fallback` merely begins — Bulbul's connect + first-chunk network latency can itself exceed a fixed arm delay, and arming any earlier risks treating the tail of the caller's *own* preceding utterance as an interruption of audio nobody has heard yet.
- Real barge-in requires the browser to keep streaming mic audio while the agent is speaking, not just while listening — `useVoiceDispatcher.ts`'s mic-gate is `locale === "listening" || (hi-IN && "speaking")`, scoped so the added branch is structurally unreachable for `en-IN` (English's gate is unchanged: `"listening"` only, per `dispatcher_live.py`'s `NO_INTERRUPTION` design).
- The system prompt bakes in a **Hindi phrasing glossary** for the most common `next_question` hints (चोट लगी है, फँसा हुआ, आग/रिसाव, होश में, साँस, खून, वाहनों की संख्या) and an explicit reply-shape rule (acknowledge what the caller just said, in varied phrasing, before asking exactly one question) — this was added after observing the agent re-ask "क्या किसी को चोट लगी है?" after the caller had already said "दो लोग घायल हैं", and after observing mechanical "जी"/"ठीक है" openers on every turn.
- Bulbul v3 does **not** support pitch/loudness/SSML (verified against Sarvam's docs — don't add UI or config assuming otherwise). The real, tunable knobs are `pace`, `temperature`, and `min_buffer_size`/`max_chunk_length` (the latter two trade prosody smoothness for a faster time-to-first-audio-chunk) — all exposed as `SARVAM_TTS_*` env vars.
- **Verified live against the real Bulbul API** (with a real `SARVAM_API_KEY`, by measuring synthesized-audio duration) that `pace` does actually work — confirmed at extremes (0.5x/2.0x) and at small increments once `temperature` was lowered enough to stop per-call stochastic variance from swamping the signal (comparing two runs at the *default* 0.6–0.7 temperature can differ by ±10% in duration from randomness alone, not from whatever parameter you changed — don't trust a single-sample before/after comparison at normal temperature). Pace has since been iterated purely on user feedback without further live testing (1.0 → 1.15 → 1.3 → 1.2 → 1.1, current) — API credits are limited, so re-verify the pace *mechanism* live only if it's in question, not every time the *value* changes; a bare number tweak doesn't need a round-trip to Sarvam. `temperature=0.7`/`min_buffer_size=50`/`max_chunk_length=150` were chosen after a previous iteration over-indexed on latency (`pace=1.0`, small 30/90 buffers) and users reported the result sounded slow and robotic — the buffer sizes are back to Sarvam's own documented defaults on the theory that more text per synthesis segment means fewer prosody "resets"; this reasoning is sound but, unlike the pace mechanism, **not independently confirmed by ear** — nobody in this loop can listen to the output.
- **Voice/gender: `SARVAM_TTS_SPEAKER` and the system prompt's self-referential grammar must always match.** Currently `shubh` (male, per user preference after comparing voices in Sarvam's playground). The Hindi system prompt in `_hindi_system_prompt()` says "पुरुष ऑपरेटर" and uses पुल्लिंग (masculine) verb forms ("समझ रहा हूँ", "दर्ज कर रहा हूँ") — if the speaker is ever switched back to a female voice (e.g. `priya`), these must be switched back to स्त्रीलिंग ("समझ रही हूँ" etc.) in the same change, or the voice will speak grammatically mismatched Hindi (a male voice saying feminine-conjugated verbs, or vice versa), which reads as more unnatural than either choice alone.
- **Emotional delivery has exactly one real lever: the text handed to Bulbul.** Reconfirmed against Sarvam's current docs (fresh fetch, not memory) that Bulbul v3 exposes NO emotion/style/persona/SSML/pause/emphasis parameter of any kind — the model is explicitly built on an LLM that infers pauses, emphasis, and tone *from the text and punctuation itself* ("analyze text and infer the prosodic elements of natural speech"). So the only way to change how it sounds is to change what it's asked to say, which is done in two places:
  - **The system prompt** now tells Gemini (which has full conversational context, so it can judge *where* a pause belongs far better than any rule-based rewrite) to write with `"..."`/`"—"` pause punctuation at emotional beats (e.g. "मुझे यह सुनकर दुख हुआ।" → "ओह... मुझे यह सुनकर सचमुच बहुत अफ़सोस हुआ।"), a concrete rotating opener pool (ओह.../अच्छा.../ठीक है.../सबसे पहले.../मैं समझ सकता हूँ...), and — newly wired up — an instruction to read and act on `tone_reminder`, a field that was *already* being sent in every tool response (inherited from `DispatcherSession._tone_reminder()` in `dispatcher_live.py`, computed from casualties/Trapped/Heavy bleeding/Conscious/Breathing state) but that the Hindi prompt never told the model to actually use. This is the "emotion should scale with severity" mechanism — distressing turns get real, paused concern; routine turns stay calm and professional — and it was sitting there unused, not something new that had to be built.
  - **`_render_for_speech()`** — a genuine code-level speech-rendering layer between Gemini's output and Bulbul (Gemini's raw reply is never sent to Bulbul directly), called from `_agent_turn` right before `_speak_or_fallback`. Deliberately narrow and deterministic (no extra LLM call — that would double Gemini latency and API cost for a project that's already latency-sensitive and credit-constrained): it only (1) normalizes a known opener followed by a flat comma into the pause punctuation actually asked for, and (2) mechanically strips an opener if it exactly repeats the previous turn's, which prompting alone can't 100%-guarantee since it depends on the model remembering. Every entry in `_OPENERS` is a complete, self-contained clause, so stripping one is always grammatically safe. Unit-tested with plain Python (no API calls) in project history — if extending this function, keep doing that; it doesn't need a live Sarvam/Vertex round-trip to verify string-transform logic.
  - What this does **not** do: rewrite Gemini's actual word choice or semantic content — that remains entirely the reasoning model's job, informed by the prompt above. Nothing here can be verified by ear (no one in this loop can listen to the output); confidence rests on Sarvam's own documented claim that punctuation drives its prosody inference, not on a subjective "sounds more human" check.
- **Pronunciation**: raw digit strings and mixed-script codes read badly through TTS. The opening line's "1033" was being read as a cardinal number ("one thousand thirty-three") because it was left as the literal digits `1033` — fixed by hardcoding `_HINDI_OPENING_LINE` (a Hindi-only constant in `dispatcher_hindi.py`, deliberately NOT importing `dispatcher_live.py`'s shared `_OPENING_LINE["hi-IN"]`, to keep English's copy completely untouched) with `1033` spelled digit-by-digit as "एक शून्य तीन तीन" — how phone/helpline numbers are actually read aloud in any language. The system prompt also now tells the model to phonetically spell out any other numeric/mixed-script code it needs to say (e.g. a highway route number like "NH-27") rather than embedding raw Latin text mid-Hindi-sentence, since a Hindi TTS engine handles code-switched text unreliably. If pronunciation issues persist, get the *exact* mispronounced word/phrase from the user before guessing further — "a few words wrong" without examples is otherwise unfalsifiable.

## Signals DPG mirror (`signals/` + `/api/signals/*`) — publish-only, never a dependency

The app mirrors its records into a locally running **Signals DPG** instance
(the `signals-dpg` TypeScript repo — Fastify, port 2742) on the `road_safety`
network, and renders that instance's aggregator dashboard in the map's
**Network** tab. Full architecture + bootstrap runbook: `signals/README.md`.
Rules that must never be violated when touching this integration:

- **Publish/mirror only — the app must stay byte-identical in behavior with Signals down or unconfigured.** All publishing goes through `src/lib/signalsPublisher.ts` (fire-and-forget, every chain ends `.catch()`, nothing awaited by UI code) and the `/api/signals/*` route handlers (always HTTP 200 with a `source` discriminator: `signals` / `no_key` / `unavailable` / `no_registry`). No existing feature reads from Signals — only the Network tab does, with honest degraded cards.
- **`signals/road_safety.network.json` is the schema source of truth** — Signals validates it at boot (boot failure = invalid file). The instance runs `ALLOW_EXTRA_SCHEMA_DATA=false` and the schemas are `additionalProperties:false`, so the mappers in `src/lib/signalsClient.ts` must emit exactly the schema's fields and **omit** null-valued optionals (a `null` fails type checks; absence doesn't).
- **Dispatch mirrors as an action stuck at status `created` — by design, never "advance" it** (hard rule 5). Signals' `update-status` may only be called by the *target* item's owner; a responder-side status change would fabricate an acknowledgement. `metric_categories` maps `created` → the `create` bucket, so the dashboard reads "Notifications Sent" honestly.
- **Two-DPG separation (2026-07 refactor; identity tiers corrected to upstream semantics 2026-07-21):** the **responder registry** (responder domain) holds EVERY responder/service entity — curated hospitals/police, synthetic ambulance/fire/towing posts, and Google-Places-synced POIs. Upstream-accurate description: entities are **stored in the Signals instance** (the stack's only system of record) and **attributed to the Aggregator org** via their owner's `onboarded_by_org_id` — upstream's Aggregator DPG is a read-only coordinator over Signals, NOT an entity store, so never describe this as "data stored in the Aggregator DPG". Registry **writes** (bootstrap + Google sync, `SIGNALS_REGISTRY_API_KEY`) run under a dedicated `network_service`-typed org (`transport-sahayak-ingest`); the aggregator org itself only reads (dashboard). The POC reads responders EXCLUSIVELY from `GET /api/aggregator/responders` (mapped server-side to the app's existing TS interfaces in `src/lib/aggregator/client.ts`); `data/*.json` responder files are ingestion fixtures for `scripts/bootstrap-aggregator.mjs` ONLY and must never be imported by `src/`. Google ingestion: `src/lib/aggregator/googleSync.ts` (corridor fan-out, 24h TTL, auto-triggered when stale by the responders route; manual `POST /api/aggregator/sync`). **Signals (control_room domain)** owns only the incident lifecycle; dispatch actions target registry responder items, resolved live by Facility ID in `publish-dispatch` (5-min cached map — no registry file). Every matchable hospital exists in the registry by construction, since matching reads its candidates from it. Long-term, real facilities would own their items as participants; the ingestion service is the POC stand-in.
- **The event log (`src/store/eventLog.ts`) stays pure** — publish hooks live at the call sites (`ReportPanel.proceedWithIncident`/`runAssessment`, `MatchingPanel.DispatchSection`), not inside store actions. Per-incident publish status lives in `src/store/signalsSyncStore.ts` (drives the "Signals ✓ / unavailable" badge — "✓" only after Signals acknowledged the create).
- Env: `SIGNALS_API_URL` / `SIGNALS_API_KEY` / `SIGNALS_AGG_ORG_ID` / `SIGNALS_REGISTRY_API_KEY` (the ingestion-service key, `network_service` org — also required for responder serving) — all server-side only (never `NEXT_PUBLIC_`). Without keys the Signals mirror is off AND map/matching layers are empty (`source:"no_key"`); a brief Aggregator outage serves the last-good in-memory payload (`source:"aggregator_cached"`).

## Production deployment — HISTORICAL (Vercel + Railway, until 2026-12)

The app used to run on Vercel with the Signals DPG and Python backend on Railway (Google Places sync
timed out on Vercel, keys lived in Vercel/Railway env, bootstrap via `psql -f schema.sql` + seed
scripts). All of that is superseded by the self-hosted stack — see "Self-hosted architecture" above
and `SELF_HOSTED_DEPLOYMENT.md`. The lessons that still apply: `drizzle-kit push` needs a TTY (we use
`psql -f apps/api/db/postgres/schema.sql`), `POSTGRES_*`/`REDIS_PASSWORD` are required even when URLs
are set, and the contract-schema disk cache in the container tmpdir survives hot reloads (recreate the
container after editing the contract).

## Secrets architecture (2026-12)

| Secret | Where | Reaches browser? |
|---|---|---|
| `NOVITA_API_KEY`, `SARVAM_API_KEY` | `ts-backend` only | **Never** |
| `SIGNALS_API_KEY`, `SIGNALS_REGISTRY_API_KEY`, `SIGNALS_AGG_ORG_ID` | `ts-web` server routes only | **Never** |
| DB passwords, `SESSION_SECRET`, `WS_TICKET_SECRET`, `BACKEND_INTERNAL_TOKEN`, `EXOTEL_WS_TOKEN` | containers that need them | **Never** |

All live in `~/.config/transport-sahayak/` (0700/0600) and are injected by `deploy/ts.sh`. Nothing secret
may ever use a `NEXT_PUBLIC_` prefix, be committed, or be logged. There is no Maps key and no map ID.

## Project File Map

```
src/
  app/
    page.tsx                   — root page, renders <MapLoader />
    layout.tsx                 — HTML shell, Tailwind, metadata
    api/
      assess/route.ts          — POST: rule-first severity (Python engine, Novita text reading, heuristic fallback)
      severity/route.ts        — (legacy alias for assess)
      aggregator/responders/route.ts — GET: ALL responder/service data (from the Aggregator DPG)
      aggregator/sync/route.ts       — POST: OSM POIs → registry ingestion (internal token / operator)
      routes/matrix/route.ts   — POST: OSRM table → drive-time matrix (NDJSON, same shape as before)
      routes/single/route.ts   — POST: OSRM route → polyline + distance
      auth/ profile/ suraksha-mitra/ ws-ticket/ geocode/ health/ — local auth, own-row data, WS tickets, Nominatim, health

  components/
    MapLoader.tsx              — dynamic import of MapView with ssr:false
    MapView.tsx                — main map component (all markers, tabs, overlays)
    LanguageToggle.tsx         — EN/HI/AS switcher in header
    TimelinePanel.tsx          — slide-in event log panel
    IncidentRecord.tsx         — full incident record overlay (printable)
    report/
      ReportPanel.tsx          — three-mode incident report (SOS / Text / Voice)
      MatchingPanel.tsx        — hospital + police matching with road-network drive-time estimates

  hooks/
    useI18n.ts                 — useT() hook, reads from useLocaleStore
    useResponders.ts           — fetches ALL responder layers from the Aggregator DPG, LAYER_TO_PLACE_TYPE map
    useVoiceInput.ts           — /ws/voice (Saaras) streaming STT hook

  i18n/
    strings.ts                 — flat string map for all UI text (EN/HI/AS)

  lib/
    types.ts                   — all TypeScript interfaces (AccidentReport, HospitalCandidate,
                                  RankedHospital, DispatchRecord, etc.)
    candidates.ts              — hospital candidate set: curated + OSM (both from the registry),
                                  dedup (≤500m or name token overlap), ranking by traffic + capability
    matching.ts                — rankHospitals(), rankPolice(), generateReasoning()
    dispatch.ts                — buildDispatchRecord(), formatSMSAlert()
    heuristic.ts               — rule-based severity scoring (fallback when AI key missing)
    incidentRecord.ts          — builds the full IncidentRecord text/object for the overlay
    geocode.ts                 — reverse geocode via /api/geocode/reverse (self-hosted Nominatim)
    server/                    — db pool, auth, rateLimit, routing (OSRM provider), backend client
    dedup.ts                   — duplicate incident detection (500m / 10 min window)

  store/
    eventLog.ts                — Zustand append-only event log
    routingStore.ts            — Zustand map polyline store
    localeStore.ts             — Zustand locale store (sessionStorage-persisted)

data/                          — all seed JSON, every record has "sample": true
  hospitals.json               — curated hospitals with trauma level + specialties
  police-stations.json         — curated police stations
  ambulance-stations.json      — 8 synthetic 108-network posts (Guwahati area)
  suraksha-mitras.json         — 5 synthetic highway patrol posts
  blackspots.json              — 9 synthetic accident blackspots
  potholes.json                — 12 synthetic road defects
  ambulances.json              — (legacy seed, superseded by ambulance-stations.json)
  mechanics.json               — (legacy seed, superseded by OSM POIs)
```

---

## MapView — Layers & Markers

### Service tab (OSM POIs via the registry)
| Layer key | Color | Marker shape | Icon |
|-----------|-------|-------------|------|
| `HOSPITAL` | Blue `#2563eb` | Rounded square | Medical cross |
| `POLICE` | Dark navy `#1e3a8a` | Rounded square | Shield + checkmark |
| `MECHANIC` | Gray `#6b7280` | Rounded square | Gear/cog |
| `PHARMACY` | Purple `#7c3aed` | Rounded square | Pill capsule |
| `GAS_STATION` | Cyan `#0891b2` | Rounded square | Fuel pump |

### Service tab (synthetic — sample data)
| Layer key | Color | Marker shape | Icon |
|-----------|-------|-------------|------|
| `AMBULANCE_STATION` | Green `#16a34a` | Circle | Star of life ⊕ |
| `SURAKSHA_MITRA` | Amber `#d97706` | Circle | Person silhouette |

### Accidents tab (synthetic — sample data)
| Layer key | Color | Marker shape | Icon |
|-----------|-------|-------------|------|
| `BLACKSPOT` | Red `#dc2626` | Triangle (warning sign) | Exclamation mark |
| `POTHOLE` | Brown `#78350f` | Diamond (road hazard marker) | Road with hole |

**Incident pin:** Amber teardrop with alert symbol + `animate-ping` pulse ring.

**Filter chips:** Each chip shows a mini version of the marker's shape (not just a circle), so the legend matches the map.

---

## Marker coordinate rules (Brahmaputra river)

The south bank of the Brahmaputra through Guwahati is roughly (refined 2026-08 for
the central riverfront, where Panbazar / Fancy Bazar / Uzan Bazar sit right on the
bank at ≈26.19N — the earlier coarser table read ~0.01° low there and wrongly
flagged real riverfront police stations / MMCH as "in river"):
- lng 91.70 → bank ≈ 26.178N
- lng 91.73 → bank ≈ 26.188N
- lng 91.75 → bank ≈ 26.193N
- lng 91.77 → bank ≈ 26.195N
- lng 91.80 → bank ≈ 26.185N

Any synthetic marker with `lat > bank_at_that_lng` is in the river. All current
synthetic markers are safely south of the bank; the curated GMCH/Nemcare/… and the
Panbazar/Latasil/MMCH riverfront facilities use real (verified) coordinates and are
on land. When adding new seed data, run the bank check:
```python
# rough formula — see data correction session for full interpolation table
if lat > bank_lat(lng):
    print("IN RIVER — fix coordinates")
```

---

## Incident Report Flow (ReportPanel)

Three modes — all produce the same `AccidentReport` object:

1. **SOS** — uses browser Geolocation API, description auto-filled as "SOS — details unknown"
2. **Text** — manual: tap map to pin location → fill description → tick conditions → submit
3. **Voice** — Web Speech API transcribes speech into the description field (editable before submit)

**Real-time incident classification hint** (as user types description):
- Keyword-matches description + selected flags
- Shows a colour-coded card (appears below the textarea, disappears when text cleared):
  - 🔴 Injury crash → "Hospital + ambulance dispatch prioritised · police alerted"
  - 🔴 Medical emergency → "Routing to nearest hospital · ambulance dispatch initiated"
  - 🔵 Road collision → "Police dispatch + hospital on standby"
  - 🟠 Vehicle breakdown → "Mechanic stations highlighted on map · tow assistance flagged"
  - 🟠 Fire/fuel hazard → "Emergency response units alerted · hospital on standby"
  - 🟡 Road hazard → "Traffic police + road authority notified"
- Also reacts to Quick Flags: "Heavy bleeding" or "Trapped" upgrades any hint to medical tier

**After submit:**
1. Duplicate check (`dedup.ts`) — 500m / 10-min window, user can proceed or skip
2. Severity assessment → POST `/api/assess` → `claude-sonnet-4-6`; falls back to `heuristicAssess()` on 401/network error (shown as amber "Heuristic fallback" card — this is by design)
3. Hospital + police matching (`MatchingPanel.tsx`) — 3-phase async:
   - Phase 1: fetch `/api/aggregator/responders?for_matching=1` (Aggregator DPG — Google-synced hospital candidates, specialty clinics filtered server-side)
   - Phase 2: POST `/api/routes/matrix` — one batch Route Matrix call for nearest 10 hospitals (TRAFFIC_AWARE)
   - Phase 3: parallel `/api/routes/single` for #1 hospital + nearest police (polyline + distance)
4. Dispatch alert preview → confirm → record logged
5. Incident Record overlay (printable)

---

## Hospital Matching Logic (`candidates.ts` + `MatchingPanel.tsx`)

1. **Candidate set:** curated + OSM-ingested hospitals, both served by the Aggregator DPG (`/api/aggregator/responders?for_matching=1`; `data/hospitals.json` is an ingestion fixture only)
2. **Dedup:** same facility if within 500m OR name token overlap (≥2 matching words >3 chars, excluding "hospital", "medical", "centre", "center", "district")
3. **Curated** keeps `traumaLevel`, `specialty[]`, `capabilitySource: "curated"`
4. **OSM-only** gets `traumaLevel: null`, `capabilitySource: "unverified"`, shows "⚠ Unverified" pill in UI
5. **Shortlist:** sort ALL candidates by haversine distance → keep nearest 10
6. **Route Matrix:** one OSRM table call → road-network drive times (no traffic)
7. **Rank:** score = `1000 - durationMin + capabilityBonus + specialtyMatches×30`
   - `capabilityBonus`: −50 unverified, +200/+100/+50 for L1/L2/L3 trauma at severity ≥ 4
8. **Display:** top 3 with road-network drive-time estimates; beds greyed "Awaiting capacity feed" (never fabricated)
9. **Route polyline:** drawn for #1 hospital + nearest police via OSRM `route`

---

## ETA Label — exact wording (never deviate)

```
Est. drive time from [Facility Name], road-network estimate (no live traffic) — vehicle leaving now
```

This describes a hypothetical drive time if a vehicle left the facility now, from OSRM's road network
with typical speeds. It does NOT imply dispatch, tracking, arrival, or knowledge of current traffic.

Route legend in MatchingPanel:
```
Est. drive time from facility, road-network estimate (no live traffic) — vehicle leaving now.
We do not track ambulances or police vehicles.
```

## i18n

- All user-visible strings are in `src/i18n/strings.ts` as a flat `Record<StringKey, Record<"EN"|"HI"|"AS", string>>`
- `useT()` hook returns a `t(key)` function bound to the current locale
- Locale stored in `useLocaleStore` (Zustand), persisted to `sessionStorage`
- Voice input locale follows UI locale (`en-IN`, `hi-IN`, `as-IN`)

---

## Zustand Stores

| Store | File | What it holds |
|-------|------|---------------|
| `useEventLog` | `store/eventLog.ts` | Append-only array of `EventEntry` objects — timestamped system events shown in TimelinePanel |
| `useRoutingStore` | `store/routingStore.ts` | Array of route polylines `{id, color, dashArray?, coords, label}` drawn on the map |
| `useLocaleStore` | `store/localeStore.ts` | Current locale string, persisted to `sessionStorage` |

Event log entry types: `incident_received`, `duplicate_check`, `assessment_complete`, `hospital_matched`, `route_estimated`, `dispatch_sent`

---

## What still needs real data to go live

| Gap | Current state | What's needed |
|-----|---------------|---------------|
| 108 ambulance stations | 8 synthetic posts | GVK EMRI / NHM Assam live roster |
| Suraksha Mitra roster | 5 synthetic patrollers | Assam Transport Dept current deployment list |
| Accident hotspots | 9 synthetic blackspots | iRAD / Assam Police FIR aggregates |
| Potholes | 12 synthetic defects | Assam PWD portal or crowdsourced feed |
| Hospital beds | "Awaiting capacity feed" shown | Hospital FHIR endpoint or NHM aggregator |
| Dispatch delivery | Message text logged only | SMS gateway (BSNL/TRAI sender ID) + delivery callback |
| Live traffic | Google Routes `TRAFFIC_AWARE` (display) + Maps JS TrafficLayer; OSRM fallback | — (in place since 2026-12-12) |
| Persistent state | Zustand in-memory | PostgreSQL append-only events table |

---

## Environment Variables

See `.env.example` (reference) and `deploy/config/{web,backend,signals}.env` (committed, non-secret
production config). Secrets: `~/.config/transport-sahayak/{secrets,generated,signals-keys}.env`.
Key knobs: `NOVITA_MODEL_<TASK>` (VOICE_HI/VOICE_EN/VOICE_AS/CHAT/SEVERITY/EXTRACT/CLEAN),
`NOVITA_FALLBACK_MODEL[_<TASK>]`, `NOVITA_REASONING_EFFORT=none`, `VOICE_LLM_TIMEOUT_S`,
`VOICE_LLM_ATTEMPTS`, `SARVAM_TTS_SPEAKER` (`shubh`, Hindi — keep the Hindi prompt's masculine grammar
in sync), `SARVAM_TTS_SPEAKER_EN` (`priya`), `SARVAM_TTS_PACE=1.1`, `SARVAM_TTS_TEMPERATURE=0.7`,
`SARVAM_TTS_MIN_BUFFER_CHARS=50`, `SARVAM_TTS_MAX_CHUNK_CHARS=150`, `ASSAMESE_TTS=auto`,
`HINDI_FILLER=false`, `HINDI_LATENCY_LOG=true`, `WS_AUTH=on`, `EXOTEL_ENABLED=true`.
The Sarvam tuning history in the Hindi section above (pace iterations, voice/gender) still applies.

## Citizen + Volunteer Accounts (Phase 1)

> **2026-12:** everything below about Supabase (browser client, RLS, `supabase/migrations`, Management
> API, `mailer_autoconfirm`) is HISTORICAL. Accounts now live in local PostgreSQL
> (`db/migrations/0001_init.sql`, tables `app_users`, `app_sessions`, `profiles`, `suraksha_mitra`, …)
> behind `/api/auth/*`, `/api/profile`, `/api/suraksha-mitra`, with ownership enforced server-side.
> Operators are no longer an email allowlist: the role is stored on the user and only
> `deploy/ts.sh create-user` can grant it. The UX (gate, guest mode, onboarding, Suraksha Mitra
> location + radius, registry mirroring, privacy rules) is unchanged.

Email/password accounts with two user-owned datasets, added 2026-07. **Client-only auth** — the app is an `ssr:false` SPA, so there is NO `@supabase/ssr`, no middleware, no server auth routes. Authenticated users read/write their **own** rows directly from the browser, scoped by RLS.

- **Two Supabase clients, kept separate on purpose:** `src/lib/supabase.ts` (untouched) is the **server-side** client the existing pothole/accident route handlers use. `src/lib/supabaseBrowser.ts` (new) is the **browser** client for auth + own-row reads/writes (`persistSession` + `autoRefreshToken`, `detectSessionInUrl:false`). Both read the same `NEXT_PUBLIC_SUPABASE_URL` / `NEXT_PUBLIC_SUPABASE_ANON_KEY` — **no new secrets, no service-role key.**
- **Tables (RLS: owner-only select/insert/update via `auth.uid()`):** `public.profiles` — citizen safety profile, 1:1 with `auth.users`; `public.suraksha_mitra` — volunteer ("Suraksha Mitra") registration, 1:1. Migration: `supabase/migrations/20260727120000_citizen_volunteer_accounts.sql` (applied to the `transport-sahayak` project via `supabase db push`). Types in `src/lib/database.types.ts` are **generated** (`supabase gen types typescript --linked --schema public`) plus a hand-maintained convenience-alias block at the bottom (`ProfileRow`/`SurakshaMitraRow`/…) derived from the generated `Database` type.
- **These are REAL user records — never tagged `sample: true`** (that label is for the synthetic seed layers only). The `data/suraksha-mitras.json` **synthetic patrol-post layer is a separate, unrelated dataset** that merely shares the name — keep them distinct. Medical + emergency-contact PII stays behind auth and is **never shown on the public map**. Nothing here fakes "contact notified" or "volunteer activated" — the volunteer form is **registration (a record) only**.
- **Prototype auth: NO OTP / NO email verification.** `signUp` returns a live session immediately and seeds a `profiles` shell (upsert). **Email confirmation is DISABLED** on the hosted project (verified via the Management API: `mailer_autoconfirm: true`; mirrored in `supabase/config.toml`). If it were ever re-enabled, `signUp` returns no session and the form honestly says "check your inbox" rather than pretending to sign in.
- **Presentation — full-screen gate (2026-07):** the app is fronted by `src/components/auth/AuthGate.tsx`, wrapped around MapView in `MapLoader.tsx` (`<AuthGate><MapView/></AuthGate>`), so the map + responder/route fetches only mount **past** the gate. Gate logic (`useAuthStore`): `!configured` → render children (NO gate — app works exactly as before without Supabase keys); `!ready` → branded navy splash (prevents a signed-in user flashing the gate — this short-circuits **before** the guest check, so it's SSR/hydration-safe); `user || isGuest` → the app; else → the landing/auth screen (brand hero + `AuthForm` + a quieter "Continue as guest" bypass).
- **Guest mode:** `isGuest` + `continueAsGuest()` in the store, persisted in `sessionStorage` (`ts_guest`) so a mid-emergency refresh doesn't re-gate. Auto-cleared whenever a real session appears (in the `getSession`/`onAuthStateChange` hydration) and in `signOut()`. **Guests can report incidents** — incident/pothole/accident writes go through the anon `/api/*` routes (server-side `src/lib/supabase.ts`), never the authed browser client, so reporting is deliberately NOT tied to having an account.
- **Post-signup onboarding:** `needsOnboarding` + `beginOnboarding()`/`finishOnboarding()`. Every `onSignedUp` (the gate's `AuthForm` AND the header `AuthModal`) calls `beginOnboarding()`; returning **sign-in never triggers it**. `src/components/auth/OnboardingFlow.tsx` (mounted by AuthGate, real users only) orchestrates the EXISTING sheets as-is: welcome → `SafetyProfileSheet` (Skip available) → "Become a Suraksha Mitra?" offer → `SurakshaMitraSheet` or Maybe later → `finishOnboarding()`.
- **Shared form:** the email/password + signup/signin-tabs logic lives ONCE in `src/components/auth/AuthForm.tsx`; both `AuthModal` (thin `Sheet` wrapper, header) and `AuthGate` (full-screen) render it — do not fork the auth flow.
- **UI (all mirror ReportPanel's sheet/field styling via `src/components/auth/ui.tsx`):** `AuthGate` (full-screen gate + splash), `AuthForm` (shared form), `AuthModal` (header modal), `OnboardingFlow`, `AuthControl` (header, next to EN/हिं toggle — guest → "Sign in" pill that upgrades and re-runs onboarding; signed-in → user chip + dropdown; sign-out clears guest and returns to the gate), `SafetyProfileSheet`, `SurakshaMitraSheet`. Reopening a form prefills saved values.
- **Operator ("admin") role — Network tab is operator-only (2026-07):** `isOperator` is **derived** (never stored/settable) from the signed-in Supabase user's email being in `OPERATOR_EMAILS` (`NEXT_PUBLIC_OPERATOR_EMAILS`, default `yashsingh1105@gmail.com`) — see `isOperatorEmail()` / `useIsOperator()` in `authStore.ts`. A signup can never grant it; the operator's password lives only in Supabase. The **Network tab** (Signals/Aggregator dispatch dashboard) shows ONLY for operators: the nav segment is hidden for citizens/guests AND the render is guarded (`tab === "NETWORK" && isOperator`), with a `useEffect` that bounces a non-operator off NETWORK to SERVICES. The gate has a quiet bottom-right **"Operator access"** entry → `OperatorSignIn.tsx` (compact, navy-stripped, no signup tab); it validates the email against the allowlist before sign-in (a citizen's creds never create a session there) and re-checks after. In the header, an operator gets an "Operator" shield chip with **Sign out only** (no safety-profile / Suraksha Mitra items — staff, not a citizen). Visibility-only change: Network data already comes via server-side Signals keys, so there's nothing to lock at the data layer. Citizen + guest flows are unchanged.
- **Volunteer location + responder-registry mirror (2026-08):** `SurakshaMitraSheet` now captures a **base location** — "Detect automatically" (`navigator.geolocation` + `reverseGeocode`) or "Set on map" (embedded `@vis.gl` `Map`/`AdvancedMarker` picker, `src/components/auth/LocationPicker.tsx`) — required before submit, shown in the incident-style solid-green set field. Persists `base_lat`/`base_lng` + a new **`location_label`** column (migration `supabase/migrations/20260803120000_suraksha_mitra_location_label.sql`, applied via the Management API `database/query` endpoint since `supabase db push` needs the DB password interactively). After the Supabase save, `publishVolunteer()` (`signalsPublisher.ts`, fire-and-forget, never awaited) mirrors the volunteer into the **Aggregator responder registry** via `POST /api/signals/publish-volunteer` (`createResponderItem`/`updateResponderItem`, registry key, server-side): `Facility Type: SURAKSHA_MITRA`, `Data Origin: volunteer`, `Sample Data: false` (real record), phone in the schema-`private` `Contact Number`, everything else in `Attributes`. **Idempotent upsert by `Facility ID` (`mitra-<userId>`)** — editing a registration updates the same item, never duplicates. Served through the existing pipeline: `toSurakshaMitra` mapper (`aggregator/client.ts`) → `surakshaMitras[]` in the responders route + `useResponders` → a `SURAKSHA_MITRA` map layer (saffron circle, person-in-shield icon, **default off**, `MapView.tsx`) + auto-counted in the operator Network dashboard's Responder Facilities.
  - **Coverage = radius, not free text (2026-08 update):** the free-text Highway / Patrol-stretch / District / City fields were removed. Coverage is now a **radius (km) around the base point** — the volunteer's notification zone — chosen via a 5/8/10 km selector (default 8), stored in a new **`coverage_radius_km`** column (migration `20260804120000_...`) and mirrored as `Attributes.coverageRadiusKm`. Shown as a translucent saffron `google.maps.Circle` (imperative via `useMap`, `AccidentDensityLayer` pattern) in the `LocationPicker` **and** on the main map for the **selected** volunteer (`VolunteerZoneCircle` + `selectedZone` state, cleared on InfoWindow close). The two location buttons use line-icons (`CrosshairIcon`/`MapIcon`, no emoji). NOTE: actual accident→volunteer notification delivery is **not built** (no delivery infra; would be a fake "notified" otherwise) — the radius is the coverage-zone record + visual only. **Contract change**: added `SURAKSHA_MITRA` to the Facility Type enum and `volunteer` to the Data Origin enum in `signals/road_safety.network.json` **and** the bundled `signals-dpg/examples/schemas/road_safety/network.json` (kept byte-identical). Signals-down degrades silently (Supabase is the source of truth); app stays byte-identical with the mirror off.
  - **PRIVACY (Phase 4):** the public marker/list shows only **first name + coverage radius + first-aid yes/no** (`SurakshaMitraPopup`, gated on `useIsOperator()`); phone, full name and precise detail are **operator-only**. Consistent with the app's client-only auth model, gating is UI-level (the responders payload still carries phone, same as the accidents layer's operator detail) — a fully server-enforced version would need role auth on the shared responders endpoint. Framing stays "registration only — not dispatched/activated".
  - **⚠ Contract-change reboot gotcha:** the local Signals caches compiled item schemas to a **file-based, no-TTL disk cache** at `os.tmpdir()/dpg-network-schema-cache` (`network_schema_cache.ts`). It **survives a `tsx watch` restart**, so after editing `network.json` the **create** path picks up new enums (fresh in-memory config) but the **update/PATCH** path reads the stale cached schema and rejects them (`INVALID_ITEM_STATE`). Fix: `rm -rf "$(node -p 'require("os").tmpdir()')/dpg-network-schema-cache"` (or a fully clean boot / fresh Railway image, whose `/tmp` starts empty). A plain hot-reload is NOT enough.
- **Out of scope (later):** facility onboarding, SOS wiring, volunteer availability-aware map filtering.

---

## Degraded Mode (missing keys / services)

| Missing | Degradation |
|-------------|-------------|
| `NOVITA_API_KEY` / Novita down | Severity = rules + explicit flags (`llmUsed:false`); chat gives deterministic replies; voice says it hit a technical problem |
| `SARVAM_API_KEY` / Sarvam down | No voice (STT/TTS); chat and the rest of the app unaffected |
| Bulbul `as-IN` (beta-gated) | Assamese replies as on-screen text (`tts_text`) |
| Signals keys / DPG down | Responder layers empty (`source:"no_key"`/`"unavailable"`, last-good cache if any); mirroring is a no-op |
| OSRM down | Google ETAs still display (no persistable figure → dispatch text says the road-network estimate is unavailable); with Google also off: straight-line ranking, no polylines (labelled) |
| Nominatim down | Stored label = coordinates; display uses Google's address if available |
| Google off / capped / key rejected | MapLibre map, OSRM ETAs, Nominatim addresses, no Places search (all labelled) |
