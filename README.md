# Transport Sahayak

A **road-accident first-response** proof-of-concept for the Guwahati metropolitan area, Assam
(the NH-27 / AT Road urban corridor), built for the Assam Transport Department. It is a live map + incident console that a
control-room operator, a citizen, or a community volunteer can use to **report a crash, assess its
severity, find the nearest hospital/police with road-network drive-time estimates, and log a dispatch
notification** — plus a conversational AI call-taker that can take the whole report by voice
(English, Hindi, Assamese), by text chat, or over a phone line (Exotel).

**Self-hosted (2026-12):** one Docker Compose project on an office server. External services are
**Novita** (LLM reasoning), **Sarvam** (speech) and **Google Maps Platform** — used for the map, live
traffic, traffic-aware drive times, nearby-facility search and addresses only (restored 2026-12-12),
with a self-hosted MapLibre / OSRM / Nominatim fallback. No Gemini / Vertex / Google speech /
Supabase / Vercel / Railway. Deployment, operations and troubleshooting:
**[`SELF_HOSTED_DEPLOYMENT.md`](./SELF_HOSTED_DEPLOYMENT.md)**.

**Public POC URL: https://srv1702669.hstgr.cloud** — HTTPS (Let's Encrypt, auto-renewed) via the
server's host nginx in front of the stack. It is a controlled proof-of-concept: do not use it for real
emergencies or real citizen data (call **112** in an emergency). Deferred on purpose: Assamese speech
output (Sarvam `as-IN` TTS is beta-gated — Assamese replies appear as on-screen text) and the Exotel
phone line (code kept, not publicly exposed).

> **Honesty over impressiveness.** This is a POC and it never fakes real-time data. There is no live
> ambulance GPS, no invented ETAs, no "dispatched & tracked" status. Drive times are clearly labelled
> as *estimates* ("vehicle leaving now"), a dispatch is only ever a *notification record*, and all
> synthetic/sample data is labelled as such in the UI. See [Ground rules](#ground-rules) and
> [`CLAUDE.md`](./CLAUDE.md) for the full contract.

---

## What's in the app

**Map & incident reporting**
- Interactive **Google map** with a **Live traffic** toggle and Map/Satellite switch (falls back
  automatically to a self-hosted MapLibre / OpenStreetMap map if Google is off or failing), with
  responder/service layers (hospitals, police, ambulance posts, fire, towing, mechanics, pharmacies,
  fuel, Suraksha Mitra volunteers) and accident layers (blackspots, potholes, citizen-reported
  accidents, density heat layer).
- Report an incident three ways — **SOS** (one tap + geolocation), **Text** (pin on map + describe),
  or **Voice** (speech-to-text into the description).
- **Rule-first severity assessment** and **hospital + police matching** with **traffic-aware
  drive-time estimates** (Google Routes — "Estimated drive time from the facility, accounting for
  current traffic, assuming departure now"; self-hosted OSRM road-network estimates as the labelled
  fallback), route polylines, and a printable incident record.
- **Search nearby** (Google Places, on explicit tap only): hospitals, police, fire stations,
  pharmacies, mechanics, tyre shops, fuel and towing, with on-demand phone numbers (click-to-call),
  opening hours and a Google Maps link. Landmark search for the incident location. Google content is
  display-only — never stored, published to the DPG, spoken by the voicebot or sent to an LLM.
- Real-time incident-classification hints, duplicate detection, and an append-only event timeline.

**AI call-taker** (Python service)
- Voice (`WS /ws/dispatcher?locale=`) in **English, Hindi and Assamese** — one shared pipeline:
  Sarvam **Saaras v3** streaming STT → **Novita** tool-calling LLM → Sarvam **Bulbul v3** streaming
  TTS, with barge-in, a single-round fast path and deterministic question sequencing. Assamese speech
  output waits on Sarvam enabling Bulbul `as-IN`; replies are shown as text until then.
- Text chat (`WS /ws/chat`) on the same tools/state machine.
- Phone calls via **Exotel AgentStream** (`WS /exotel/ws`, token-protected).
- Plain speech-to-text (`WS /ws/voice`, Saaras).

**Accounts & roles** (local PostgreSQL, backend-managed sessions)
- **Citizens** sign up with email/password and keep a personal safety profile.
- **Suraksha Mitra volunteers** register a base location + coverage radius and appear as a map layer
  (public view: first name + coverage + first-aid status only).
- **Operators** (provisioned by a server administrator) get the **Network** tab: the Signals/Aggregator
  dashboard + exports, **Post-Call Analytics**, and the **Ambiguity review** for likely duplicates.
  All permissions are enforced server-side.

**Data backbone (Signals DPG, self-hosted)**
- Every responder/service entity is served from the **Signals DPG** responder registry (curated and
  synthetic fixtures, OpenStreetMap POIs, volunteers). Incidents, severity updates and dispatch
  notification records are published to its `control_room` domain; the aggregator dashboard reads
  both. Pinned upstream version and rationale: [`deploy/signals/PIN.md`](./deploy/signals/PIN.md).

---

## Architecture

```
 Browser ── HTTPS https://srv1702669.hstgr.cloud (host nginx, Let's Encrypt) ──▶ ts-proxy (nginx, 127.0.0.1:8091)
                                             ├─ /, /api/*  → ts-web      Next.js 16 (auth, CSRF, rate limits)
                                             ├─ /ws/*, /exotel/ws → ts-backend  FastAPI (voice, chat, STT, severity)
                                             └─ /map/*     → PMTiles, style, glyphs, sprites
 internal network (no internet):
   ts-app-db (Postgres 16) · ts-signals-api (Signals DPG) · ts-signals-db (Postgres 17)
   ts-signals-redis · ts-osrm (routing) · ts-nominatim (geocoding)
 outbound: ts-backend → Novita (LLM), Sarvam (STT/TTS)
```

## Tech stack

| Concern | Choice |
|---|---|
| Frontend | Next.js 16 (App Router, standalone) · TypeScript · Tailwind CSS v4 |
| Map | Google Maps JS (`@vis.gl/react-google-maps`, Map ID, Advanced Markers, TrafficLayer); fallback MapLibre GL JS + PMTiles (OSM Bright), supercluster |
| Routing / drive times | Google Routes API `TRAFFIC_AWARE` (matrix + routes, display); OSRM (MLD, car) — independent figures + fallback, no traffic |
| Facility search | Google Places API (New) — on demand, display-only, capped |
| Geocoding | Google Geocoding (display address) + self-hosted Nominatim (stored label, fallback) |
| Responder data | Signals DPG responder registry (Aggregator) — OSM POIs ingested offline |
| Severity | Python rule-first engine; Novita reads free text only, never overrides rules |
| Voice (EN / HI / AS) | Sarvam Saaras v3 → Novita (`zai-org/glm-5.3-flash`) → Sarvam Bulbul v3 |
| Standalone mic dictation (`/ws/voice`) | Novita speech recognition (MiniMax `asr-1.0` served by Novita) — server-side VAD segmentation, one transcription request per utterance (incremental, not native streaming) |
| Text chat | Novita (`tencent/hy4-flash`) |
| Accounts / DB | PostgreSQL + scrypt passwords + HttpOnly session cookies |
| State | Zustand · i18n via a flat EN/HI/AS string map |

Model selection and benchmarks: [`docs/MODEL_SELECTION.md`](./docs/MODEL_SELECTION.md).

---

## Running it

**Production / server:** see [`SELF_HOSTED_DEPLOYMENT.md`](./SELF_HOSTED_DEPLOYMENT.md)
(`deploy/ts.sh up -d --build`, DPG bootstrap, operator provisioning, backup/restore).

**Local development** (against the stack's services or your own):
```bash
npm install                    # also copies the MapLibre worker into public/map/
cp .env.example .env.local     # fill in DATABASE_URL, SIGNALS_*, WS_TICKET_SECRET, …
npm run db:migrate
npm run dev                    # http://localhost:3000

pip install -r requirements.txt
uvicorn app:app --reload --port 8000
```
`.env.example` is the annotated reference. Without Novita/Sarvam keys the backend degrades
(rules-only severity, deterministic chat replies, no voice); without Signals keys the responder layers
are empty — nothing else breaks.

### Tests
```bash
python tests.py                                  # Python regression suite (no network)
npm run typecheck && npm run build && npx eslint
python3 scripts/selfhost_smoke.py                # HTTP end-to-end against a running stack
deploy/scripts/verify-backup.sh                  # restore newest encrypted backup into scratch containers
```
Live voice/chat/Exotel protocol tests: `scripts/voice_e2e.py`, `scripts/protocol_e2e.py`
(see the deployment guide).

---

## Repo layout

```
src/
  app/api/                   route handlers: auth, profile, suraksha-mitra, assess, guess,
                             aggregator (registry reads + OSM ingestion), routes (OSRM),
                             geocode, signals (publish/dashboard/export), call-metrics,
                             incident-reviews, potholes, accidents, ws-ticket, health
  proxy.ts                   CSRF origin check for state-changing /api requests
  components/
    MapView.tsx              the map: all layers, markers, popups, panels
    map/maplibre.tsx         MapLibre wrapper (Map, markers, circles, polylines, info windows)
    report/ auth/ operator/ signals/
  lib/server/                db pool, auth/sessions, rate limiting, routing provider, backend client
  hooks/ lib/ store/ i18n/

severity_engine/  app.py     rule-first severity, voice/chat dispatchers, Sarvam + Novita clients
integrations/exotel/         Exotel AgentStream adapter
db/migrations/               application PostgreSQL schema
deploy/                      Compose project, Dockerfiles, nginx, configs, Signals bootstrap,
                             map-data preparation, backup/restore
signals/                     Signals DPG network contract (road_safety)
data/                        labelled sample seed data (registry ingestion fixtures only)
docs/MODEL_SELECTION.md      Novita model benchmark + rationale
CLAUDE.md                    deep-dive on every subsystem + the hard rules
```

---

## Ground rules

These are enforced throughout the code and UI:

1. **No fake real-time data.** No live vehicle GPS, no invented ETAs, no auto-escalation timers. (A
   clearly-labelled *simulated* ambulance marker may animate along a highlighted route as a visual aid.)
2. **Drive times are road-network estimates** — "Est. drive time from [Facility], road-network estimate
   (no live traffic) — vehicle leaving now." Never "ambulance arriving in X", never "current traffic"
   (there is no traffic source). We do not track vehicles.
3. **No phantom infrastructure.** If a feature would need field equipment that doesn't exist, it isn't built.
4. **Sample data is labelled** — in code and with an amber banner in the UI.
5. **A dispatch is a notification record only** — who was notified, what, when. No acknowledgement or
   en-route status is ever implied.

---

## More detail

- **[`SELF_HOSTED_DEPLOYMENT.md`](./SELF_HOSTED_DEPLOYMENT.md)** — deployment, secrets, models, DPG
  bootstrap, auth, Exotel, backup/restore, troubleshooting.
- **[`CLAUDE.md`](./CLAUDE.md)** — subsystem deep-dive and hard rules.
- **[`signals/README.md`](./signals/README.md)** — Signals DPG integration semantics.
- **[`integrations/exotel/README.md`](./integrations/exotel/README.md)** — phone-line integration.

Map data © OpenStreetMap contributors (ODbL) · tiles schema © OpenMapTiles.
