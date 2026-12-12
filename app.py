"""
app.py — FastAPI wrapper around the rule-first severity engine.

Self-hosted (deploy/docker-compose.yml): runs as the `backend` container
behind the stack's nginx proxy. Only the WebSocket routes (/ws/*, /exotel/*)
are exposed through the proxy; the REST routes (/assess, /guess, ...) are
reached by the Next.js server over the internal Docker network.

Local:
    pip install -r requirements.txt
    uvicorn app:app --reload --port 8000

External AI providers: Novita (reasoning, llm_reasoning.py) and Sarvam
(Saaras STT / Bulbul TTS, sarvam_speech.py) only. No Google Cloud credentials.
"""
import asyncio
import logging
import os
from pathlib import Path
from typing import Optional


def _load_env_file(path: Path) -> None:
    """Minimal, dependency-free .env loader for local `uvicorn app:app` runs.

    python-dotenv is NOT a project dependency, and uvicorn does not read .env on
    its own, so without this the backend process only ever saw whatever env vars
    were exported in its launch shell -- meaning SARVAM_API_KEY (and the other
    SARVAM_TTS_*/NOVITA_* knobs) sitting in the repo-root .env were invisible,
    and the Hindi dispatcher reported "not configured on the server" even though
    the key was right there in .env. CLAUDE.md documents .env as the intended local-uvicorn
    config source, so this just makes that real.

    Only sets keys NOT already present in os.environ, so a real exported env var
    always wins; and it's a no-op in production (Railway sets real env vars and
    ships no .env file). Parses simple KEY=VALUE lines only -- fine for the
    single-line keys here; multi-line values are not supported."""
    if not path.is_file():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


# Load .env BEFORE importing severity_engine, so its module-level os.environ.get
# reads (Novita/Sarvam model names, TTS knobs, etc.) also see these values.
_ROOT = Path(__file__).resolve().parent
_load_env_file(_ROOT / ".env")
_load_env_file(_ROOT / ".env.local")

from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from severity_engine import engine
from severity_engine.classifier import (
    INDEX,
    _CATEGORY_MAP,
    get_categories as _get_categories,
    get_subtypes_for as _get_subtypes_for,
    guess as _clf_guess,
)
from severity_engine import llm_reasoning
from severity_engine.dispatcher_live import SUPPORTED_LANGUAGES as _DISPATCHER_BASE_LANGUAGES
from severity_engine.dispatcher_hindi import HindiDispatcherSession
from severity_engine.dispatcher_english import EnglishDispatcherSession
from severity_engine.dispatcher_assamese import AssameseDispatcherSession
from severity_engine.dispatcher_chat import TextChatSession
from severity_engine.llm_reasoning import LLMCredentialsError
from severity_engine.sarvam_speech import SarvamCredentialsError
from severity_engine.voice_stream import (
    SUPPORTED_LANGUAGES,
    SpeechCredentialsError,
    stream_transcripts,
)
from severity_engine.ws_auth import auth_enabled as _ws_auth_enabled, verify_ticket

DISPATCHER_LANGUAGES = (*_DISPATCHER_BASE_LANGUAGES, "as-IN")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("app")

app = FastAPI(title="Transport Sahayak — Rule-First Severity Engine", version="1.0")

# allow the local Next.js dev server to call this during the demo
_ALLOWED_ORIGINS = [o.strip() for o in os.environ.get("APP_ALLOWED_ORIGINS", "").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_ORIGINS or ["http://localhost:3000"],
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


# ── Public-exposure guards for the browser AI WebSockets ─────────────────────
# Every session drives paid Novita/Sarvam calls, so besides the single-use
# ticket each one is bounded in wall-clock time, and the number of concurrent
# AI sessions in this process is capped. Overflow is refused with an explicit
# message (close 4429) — never queued silently.
_WS_MAX_SESSION_S = {
    "voice": float(os.environ.get("WS_MAX_SESSION_S_VOICE", "660")),       # STT: 10 min audio cap + flush
    "dispatcher": float(os.environ.get("WS_MAX_SESSION_S_DISPATCHER", "1200")),
    "chat": float(os.environ.get("WS_MAX_SESSION_S_CHAT", "1800")),
}
_WS_MAX_CONCURRENT = int(os.environ.get("WS_MAX_CONCURRENT_SESSIONS", "24"))
_ws_active = 0


async def _run_bounded(websocket: WebSocket, scope: str, coro) -> None:
    """Run one authorised WS session under the concurrency + duration caps."""
    global _ws_active
    if _ws_active >= _WS_MAX_CONCURRENT:
        coro.close()
        logger.warning("Refusing /ws/%s: %d concurrent AI sessions (cap %d)", scope, _ws_active, _WS_MAX_CONCURRENT)
        await _safe_send_json(websocket, {"type": "error", "message": "The service is busy right now. Please try again in a minute."})
        try:
            await websocket.close(code=4429)
        except Exception:
            pass
        return
    _ws_active += 1
    try:
        await asyncio.wait_for(coro, timeout=_WS_MAX_SESSION_S.get(scope, 1200.0))
    except asyncio.TimeoutError:
        logger.warning("/ws/%s session reached its %.0fs limit; closing", scope, _WS_MAX_SESSION_S.get(scope, 1200.0))
        await _safe_send_json(websocket, {"type": "error", "message": "Session time limit reached. Please start a new session."})
        try:
            await websocket.close(code=4408)
        except Exception:
            pass
    finally:
        _ws_active -= 1


async def _authorize_ws(websocket: WebSocket, scope: str) -> bool:
    """Accept the socket, then require a valid single-use ticket (ws_auth.py).
    On failure send one error frame and close with 4401 (policy violation)."""
    await websocket.accept()
    if not _ws_auth_enabled():
        return True
    if verify_ticket(websocket.query_params.get("ticket"), scope):
        return True
    logger.warning("Rejected /ws/%s connection: missing or invalid ticket", scope)
    await _safe_send_json(websocket, {"type": "error", "message": "Not authorised. Please reload the page and try again."})
    try:
        await websocket.close(code=4401)
    except Exception:
        pass
    return False


class Signals(BaseModel):
    casualties: int = 0
    fatalities: int = 0
    fire: bool = False
    hazmat: bool = False
    entrapment: bool = False
    roadBlocked: bool = False
    vulnerableVictim: bool = False
    vehiclesInvolved: int = 1


class Location(BaseModel):
    km: Optional[float] = None
    latlng: Optional[list] = None


class Incident(BaseModel):
    subType: Optional[str] = None
    category: Optional[str] = None
    description: Optional[str] = None
    language: Optional[str] = "en"


class AssessRequest(BaseModel):
    incident: Incident
    signals: Signals = Signals()
    location: Optional[Location] = None


@app.get("/health")
def health():
    return {"ok": True, "records": len(INDEX)}


@app.get("/debug/llm")
def debug_llm():
    """
    Diagnostic only (INTERNAL — not routed by the public proxy): one trivial
    Novita call, surfacing the real error instead of the silent None the
    assess() pipeline returns on failure by design. Never returns the key.
    """
    ok, detail = llm_reasoning.health_check()
    return {"ok": ok, "detail": detail, "models": {t: llm_reasoning.model_for(t) for t in
            ("voice_hi", "voice_en", "voice_as", "chat", "severity", "extract")},
            "fallback": llm_reasoning.fallback_model_for("chat")}


@app.get("/metrics/llm")
def metrics_llm(x_internal_token: Optional[str] = Header(default=None)):
    """INTERNAL token/latency usage per (task, model) since process start —
    counts and timings only, never prompt or completion text. Requires the
    x-internal-token header (never routed by the public proxy either)."""
    if not _internal_ok(x_internal_token):
        raise HTTPException(status_code=401, detail="unauthorized")
    return {"usage": llm_reasoning.usage_snapshot()}


@app.get("/subtypes")
def subtypes():
    """Every sub-type with its curated category (deduped by subType string)."""
    seen: set[str] = set()
    result = []
    for r in INDEX:
        st = r["subType"]
        if st not in seen:
            seen.add(st)
            result.append({"category": _CATEGORY_MAP.get(st, "Other"), "subType": st})
    return result


@app.get("/categories")
def categories():
    """Return [{category, count}] sorted descending by count."""
    return _get_categories()


@app.get("/categories/subtypes")
def category_subtypes(name: str):
    """Return sorted list of subType strings in this category (name as query param to avoid slash routing issues)."""
    return _get_subtypes_for(name)


class GuessRequest(BaseModel):
    description: str


@app.post("/guess")
def guess_endpoint(req: GuessRequest):
    """Classify a free-text description; returns a confirm-card payload."""
    return _clf_guess(req.description)


@app.post("/assess")
def assess(req: AssessRequest):
    return engine.assess(
        req.incident.model_dump(),
        req.signals.model_dump(),
        req.location.model_dump() if req.location else None,
    )


# ── Internal LLM helpers for the Next.js server (replace the former Anthropic
# calls in src/lib/aiClassify.ts and src/app/api/voice-clean) ────────────────
# INTERNAL ONLY: nginx never routes these; the web container calls them over the
# private Docker network and must present BACKEND_INTERNAL_TOKEN. Both return a
# null/"unavailable" result on any failure — the caller keeps its deterministic
# answer (keyword guess / raw transcript); nothing is ever fabricated.

def _internal_ok(token: Optional[str]) -> bool:
    expected = os.environ.get("BACKEND_INTERNAL_TOKEN", "")
    if not expected:
        return os.environ.get("WS_AUTH", "on").lower() == "off"   # dev only
    import hmac
    return bool(token) and hmac.compare_digest(token, expected)


_TAXONOMY_TEXT: Optional[str] = None


def _taxonomy_text() -> str:
    global _TAXONOMY_TEXT
    if _TAXONOMY_TEXT is None:
        parts = []
        for cat in _get_categories():
            name = cat["category"] if isinstance(cat, dict) else cat
            parts.append(f"## {name}\n" + "\n".join(_get_subtypes_for(name)))
        _TAXONOMY_TEXT = "\n\n".join(parts)
    return _TAXONOMY_TEXT


_CLASSIFY_SYSTEM = (
    "You classify a road-accident first-response report into an official incident taxonomy.\n"
    "The report may be in English, Hindi (Devanagari), Assamese, or Hinglish. Translate as needed.\n"
    "Pick the SINGLE incident type that best matches what the reporter described.\n"
    "You MUST copy the chosen value EXACTLY from the taxonomy below — never invent or reword a type.\n"
    "Respond with ONLY JSON: {\"subType\":\"<exact type from the list>\",\"confidence\":<0.0-1.0>}\n"
    "If nothing in the taxonomy plausibly fits, respond: {\"subType\":null,\"confidence\":0}\n\n"
    "TAXONOMY (grouped by category):\n"
)

_CLEAN_SYSTEM = (
    "You are cleaning up a voice-transcribed road accident report.\n"
    "Fix punctuation, capitalise sentences, and correct obvious misrecognitions of accident vocabulary "
    "(e.g. \"am balance\" -> \"ambulance\", \"mota cycle\" -> \"motorcycle\").\n"
    "Do NOT add or remove any facts. Do NOT translate between languages.\n"
    "Respond with ONLY JSON: {\"cleaned\":\"<the corrected text>\"}"
)


class LLMTextRequest(BaseModel):
    text: str
    locale: Optional[str] = None


@app.post("/internal/llm/classify")
def internal_llm_classify(req: LLMTextRequest, x_internal_token: Optional[str] = Header(default=None)):
    if not _internal_ok(x_internal_token):
        raise HTTPException(status_code=401, detail="unauthorized")
    text = (req.text or "").strip()[:2000]
    if not text:
        return {"subType": None, "confidence": 0, "source": "empty"}
    if not llm_reasoning.is_configured():
        return {"subType": None, "confidence": 0, "source": "unavailable"}
    out = llm_reasoning.llm_json(text, task="severity", max_tokens=80, timeout=6.0,
                                 system=_CLASSIFY_SYSTEM + _taxonomy_text())
    if not isinstance(out, dict):
        return {"subType": None, "confidence": 0, "source": "unavailable"}
    st = out.get("subType")
    conf = out.get("confidence")
    return {"subType": st if isinstance(st, str) else None,
            "confidence": float(conf) if isinstance(conf, (int, float)) and not isinstance(conf, bool) else None,
            "source": "llm"}


@app.post("/internal/llm/voice-clean")
def internal_llm_voice_clean(req: LLMTextRequest, x_internal_token: Optional[str] = Header(default=None)):
    if not _internal_ok(x_internal_token):
        raise HTTPException(status_code=401, detail="unauthorized")
    text = (req.text or "").strip()[:4000]
    if not text:
        return {"cleaned": None, "source": "empty"}
    if not llm_reasoning.is_configured():
        return {"cleaned": None, "source": "unavailable"}
    hint = {"hi-IN": " The text is in Hindi (Devanagari script).",
            "as-IN": " The text is in Assamese (Bengali-Assamese script)."}.get(req.locale or "", "")
    out = llm_reasoning.llm_json(text, task="clean", max_tokens=700, timeout=8.0, system=_CLEAN_SYSTEM + hint)
    cleaned = out.get("cleaned") if isinstance(out, dict) else None
    if not isinstance(cleaned, str) or not cleaned.strip():
        return {"cleaned": None, "source": "unavailable"}
    return {"cleaned": cleaned.strip(), "source": "llm"}


async def _safe_send_json(websocket: WebSocket, payload: dict) -> None:
    """Best-effort send — the socket may already be closing/closed by the
    time an error is ready to report; never let that raise a second error."""
    try:
        await websocket.send_json(payload)
    except Exception:
        logger.debug("Could not send message on /ws/voice (socket likely closed)", exc_info=True)


@app.websocket("/ws/voice")
async def voice_stream_ws(websocket: WebSocket) -> None:
    if not await _authorize_ws(websocket, "voice"):
        return
    await _run_bounded(websocket, "voice", _voice_session(websocket))


async def _voice_session(websocket: WebSocket) -> None:
    """
    Standalone speech-to-text over WebSocket, backed by Novita (MiniMax
    asr-1.0 via Novita) with server-side utterance segmentation — see
    severity_engine/voice_stream.py. Incremental file-based transcription,
    NOT native streaming STT (Sarvam Saaras before 2026-12-12, Google Chirp
    before the self-hosted migration). The conversational voicebots still use
    Saaras — this endpoint only.

    Client protocol: connect with ?locale=en-IN, hi-IN or as-IN (defaults to
    en-IN if omitted/unrecognized) and ?ticket=<ws ticket>. After the
    handshake, send raw PCM16/16kHz/mono audio as binary WebSocket frames, in
    small chunks, for as long as recording is active; send any text frame
    (the client sends "__end__") to signal "no more audio" WITHOUT closing
    the socket — the server needs a beat to flush the last transcript back
    before the connection goes away, so it closes the socket itself once
    streaming is done. Abruptly closing from the client works too (handled
    as a normal disconnect) but risks losing an in-flight final result — this
    raced and silently dropped the last utterance during testing, hence the
    explicit end-of-audio signal instead of relying on close alone. Server
    sends JSON text frames back: {"type": "final", "text": "..."} per
    utterance (no partials, so "interim" is never sent), or
    {"type": "error", "message": "..."}.
    """
    language_code = websocket.query_params.get("locale", "")
    if language_code not in SUPPORTED_LANGUAGES:
        language_code = "en-IN"
    logger.info("Client connected to /ws/voice (language=%s)", language_code)

    audio_queue: "asyncio.Queue[Optional[bytes]]" = asyncio.Queue(maxsize=200)  # ~20 s of 100 ms chunks
    chunks_received = 0

    async def receive_loop() -> None:
        nonlocal chunks_received
        try:
            while True:
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                if message.get("bytes") is not None:
                    chunks_received += 1
                    await audio_queue.put(message["bytes"])
                elif message.get("text") is not None:
                    # any text frame means "no more audio" — end the request
                    # stream so Speech-to-Text can finalize and we can flush
                    # the last result back before the socket closes.
                    logger.info("Received end-of-audio signal on /ws/voice")
                    break
        except WebSocketDisconnect:
            logger.info("Client disconnected from /ws/voice (%d chunk(s) received)", chunks_received)
        except Exception:
            logger.exception("Error receiving audio on /ws/voice")
        finally:
            await audio_queue.put(None)  # sentinel: tells audio_iterator to stop

    async def audio_iterator():
        while True:
            chunk = await audio_queue.get()
            if chunk is None:
                break
            yield chunk

    receive_task = asyncio.create_task(receive_loop())

    try:
        async for event in stream_transcripts(audio_iterator(), language_code=language_code):
            await _safe_send_json(websocket, event)
    except SpeechCredentialsError as e:
        logger.error("Speech-to-Text credentials error: %s", e)
        await _safe_send_json(
            websocket, {"type": "error", "message": "Speech recognition is not configured on the server."}
        )
    except WebSocketDisconnect:
        logger.info("Client disconnected from /ws/voice mid-stream")
    except Exception:
        logger.exception("Unexpected error on /ws/voice")
        await _safe_send_json(
            websocket, {"type": "error", "message": "Unexpected server error during speech recognition."}
        )
    finally:
        receive_task.cancel()
        if chunks_received == 0:
            logger.info("No audio received on /ws/voice before the stream ended (empty recording)")
        try:
            await websocket.close()
        except Exception:
            pass


@app.websocket("/ws/dispatcher")
async def dispatcher_ws(websocket: WebSocket) -> None:
    if not await _authorize_ws(websocket, "dispatcher"):
        return
    await _run_bounded(websocket, "dispatcher", _dispatcher_session(websocket))


async def _dispatcher_session(websocket: WebSocket) -> None:
    """
    Conversational voice dispatcher over WebSocket.

    All three languages run ONE pipeline — Sarvam Saaras v3 (STT) + Novita
    reasoning + Sarvam Bulbul v3 (TTS): hi-IN -> dispatcher_hindi.py,
    en-IN -> dispatcher_english.py, as-IN -> dispatcher_assamese.py (subclasses
    of the Hindi session). All speak the exact same client protocol below.

    Client protocol: connect with ?locale=en-IN, hi-IN or as-IN (defaults to
    en-IN) and ?ticket=<ws ticket>. Send raw PCM16/16kHz/mono audio as binary frames while the caller
    is speaking, and JSON text frames for control messages:
    {"type":"location_result"|"location_error", "requestId":..., ...} in
    response to a server "request_location" message, or {"type":"end"} to end
    the call. Server sends binary PCM16/24kHz/mono synthesized speech back,
    plus JSON text frames: {"type":"ready"}, {"type":"status","state":...},
    {"type":"form_update","field":...,"value":...},
    {"type":"request_location","requestId":...},
    {"type":"submitted","incident":{...}}, {"type":"turn_complete"},
    {"type":"interrupted"}, {"type":"transcript",...} (internal, not
    rendered), or {"type":"error","message":...}.
    """
    language_code = websocket.query_params.get("locale", "")
    if language_code not in DISPATCHER_LANGUAGES:
        language_code = "en-IN"
    logger.info("Client connected to /ws/dispatcher (language=%s)", language_code)

    if language_code == "hi-IN":
        session = HindiDispatcherSession(websocket)
    elif language_code == "as-IN":
        session = AssameseDispatcherSession(websocket)
    else:
        session = EnglishDispatcherSession(websocket)
    try:
        await session.run()
    except (SarvamCredentialsError, LLMCredentialsError) as e:
        logger.error("Voice dispatcher credentials error: %s", e)
        await _safe_send_json(
            websocket, {"type": "error", "message": "The voice dispatcher is not configured on the server."}
        )
    except WebSocketDisconnect:
        logger.info("Client disconnected from /ws/dispatcher")
    except Exception:
        logger.exception("Unexpected error on /ws/dispatcher")
        await _safe_send_json(
            websocket, {"type": "error", "message": "Unexpected server error in the voice dispatcher."}
        )
    finally:
        try:
            await websocket.close()
        except Exception:
            pass


@app.websocket("/ws/chat")
async def chat_ws(websocket: WebSocket) -> None:
    if not await _authorize_ws(websocket, "chat"):
        return
    await _run_bounded(websocket, "chat", _chat_session(websocket))


async def _chat_session(websocket: WebSocket) -> None:
    """English-only AI TEXT-chat dispatcher (typed, no audio). Backed by
    severity_engine/dispatcher_chat.TextChatSession, which SUBCLASSES the shared
    DispatcherSession to reuse its tool handlers / DispatcherState / next_question
    sequencing / submit gating / transcript backstop verbatim; reasoning is
    Novita (NOVITA_MODEL_CHAT). Same browser-facing protocol as /ws/dispatcher
    (form_update / request_location / submitted / dispatch_update / call_complete)
    minus every audio frame, plus {user_text} in / {assistant_text} out. English
    only — no locale routing. Degrades to deterministic replies if Novita is
    unavailable; never touches the voice endpoints or Exotel."""
    logger.info("Client connected to /ws/chat")
    session = TextChatSession(websocket)
    try:
        await session.run()
    except WebSocketDisconnect:
        logger.info("Client disconnected from /ws/chat")
    except Exception:
        logger.exception("Unexpected error on /ws/chat")
        await _safe_send_json(
            websocket, {"type": "error", "message": "Unexpected server error in the chat dispatcher."}
        )
    finally:
        try:
            await websocket.close()
        except Exception:
            pass


# ── Exotel AgentStream (telephony transport: en-IN / hi-IN / as-IN) ──────────
# WHY this is the ONLY edit to app.py: this module owns the FastAPI `app` and
# EVERY WebSocket route registration, so a new endpoint must be mounted here —
# there is no other registration point. It is purely additive, guarded by
# EXOTEL_ENABLED (off by default => zero effect on the existing browser service),
# and touches no existing route. All Exotel code lives under integrations/exotel/.
try:
    from integrations.exotel.websocket import register as _register_exotel
    _register_exotel(app)
except Exception:
    logger.exception("Failed to mount the Exotel integration (existing service left unaffected)")
