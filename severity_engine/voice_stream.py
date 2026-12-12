"""
voice_stream.py — standalone speech-to-text for /ws/voice, backed by **Novita**
(2026-12 final round; previously Sarvam Saaras v3, before that Google Chirp).

Provider: Novita's speech-recognition endpoint
    POST https://api.novita.ai/v3/minimax-en/v1/speech_to_text
    (multipart: model=asr-1.0, response_format=json, file=<wav>; Bearer NOVITA_API_KEY)
— the MiniMax ASR model as served and billed by Novita. Verified live
2026-12-12: English, Hindi and Hindi-English code-mixed speech transcribe well
with automatic language detection (Hindi comes back in Devanagari with English
loanwords kept in Latin script). The `language` header only accepts a fixed
list that does NOT include `hi` (HTTP 400), so it is sent for en-IN only and
omitted (auto-detect) otherwise. Novita's documented GLM-ASR endpoint
(/v3/glm-asr) returns 404 "route not found" on this account and there is no
OpenAI-compatible /audio/transcriptions route.

HONEST PROTOCOL NOTE — this is *incremental file-based* transcription, not
native streaming STT. The endpoint takes a complete audio file, so this module
segments the live microphone stream itself with a small energy-based voice
activity detector (VAD) and transcribes each completed utterance as one bounded
WAV request. Consequences:
  * the browser receives one {"type": "final", "text": ...} per utterance,
    shortly after the speaker pauses (pause detection + one HTTP round trip);
  * no {"type": "interim"} partials are produced (the client contract already
    treats them as optional — unchanged from the Saaras implementation).

Guarantees:
  * ordering — segments carry sequence numbers and finals are emitted strictly
    in order even though up to _CONCURRENCY requests run in parallel;
  * no duplicates — segments are disjoint slices of the audio (no overlap),
    each is transcribed exactly once (retries are of the same request);
  * no silent drops — on end-of-audio the open segment is flushed and every
    pending request is awaited (bounded by _FINAL_WAIT_S); a segment that still
    fails after retries produces an explicit error frame, never invented text;
  * bounded resources — per-segment length cap (forced cut at the quietest
    frame), per-session audio cap, bounded in-flight requests, per-request
    timeout, bounded retries with backoff, cancellation on disconnect.

Silence / noise: segments with too little voiced audio are never sent; the
provider returns "" for silence (verified), and empty results are skipped.
"""
from __future__ import annotations

import array
import asyncio
import io
import logging
import math
import os
import time
import wave
from collections import deque
from typing import AsyncIterator, Dict, List, Optional

import httpx

logger = logging.getLogger("voice_stream")

# Locales accepted on /ws/voice (the UI selector offers EN/HI). as-IN is
# accepted for protocol compatibility and transcribed with auto-detect — the
# provider does not list Assamese, so its quality is UNVERIFIED.
SUPPORTED_LANGUAGES = ("en-IN", "hi-IN", "as-IN")

_SAMPLE_RATE_HZ = 16000
_FRAME_MS = 20
_FRAME_SAMPLES = _SAMPLE_RATE_HZ * _FRAME_MS // 1000          # 320
_FRAME_BYTES = _FRAME_SAMPLES * 2                              # PCM16 mono


def _env_f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


_ASR_URL = os.environ.get("NOVITA_ASR_URL", "https://api.novita.ai/v3/minimax-en/v1/speech_to_text")
_ASR_MODEL = os.environ.get("NOVITA_ASR_MODEL", "asr-1.0")
# Locale → provider `language` header. Empty = header omitted (auto-detect).
_LANG_HEADER = {"en-IN": os.environ.get("NOVITA_ASR_LANG_EN", "en"), "hi-IN": "", "as-IN": ""}

_REQUEST_TIMEOUT_S = _env_f("VOICE_STT_REQUEST_TIMEOUT_S", 20.0)
_MAX_ATTEMPTS = max(1, int(_env_f("VOICE_STT_ATTEMPTS", 3)))
_RETRY_BACKOFF_S = (0.5, 1.5, 3.0)
_CONCURRENCY = max(1, int(_env_f("VOICE_STT_CONCURRENCY", 2)))
_MAX_PENDING = max(_CONCURRENCY, int(_env_f("VOICE_STT_MAX_PENDING", 8)))
_FINAL_WAIT_S = _env_f("VOICE_STT_FINAL_WAIT_S", 12.0)

# VAD tuning (milliseconds unless noted).
_END_SILENCE_MS = _env_f("VOICE_STT_END_SILENCE_MS", 700)      # pause that closes an utterance
_PREROLL_MS = _env_f("VOICE_STT_PREROLL_MS", 300)              # audio kept before speech onset
_TRAIL_KEEP_MS = 300                                           # silence kept after the last voiced frame
_MIN_SPEECH_MS = _env_f("VOICE_STT_MIN_SPEECH_MS", 250)        # less voiced audio than this = noise, not sent
_MAX_SEGMENT_S = _env_f("VOICE_STT_MAX_SEGMENT_S", 25.0)       # forced cut (at the quietest recent frame)
_CUT_SEARCH_S = 3.0
_MAX_SESSION_AUDIO_S = _env_f("VOICE_STT_MAX_SESSION_AUDIO_S", 600.0)
_MIN_RMS = _env_f("VOICE_STT_MIN_RMS", 250.0)                  # absolute floor for "voiced"
_NOISE_FACTOR = _env_f("VOICE_STT_NOISE_FACTOR", 2.5)          # voiced = rms > max(floor, noise*factor)
_ONSET_FRAMES = 3                                              # voiced frames (of the last 5) that open a segment


class SpeechCredentialsError(RuntimeError):
    """NOVITA_API_KEY missing — app.py reports "not configured" to the client."""


class TranscriptionError(RuntimeError):
    pass


def _api_key() -> str:
    key = os.environ.get("NOVITA_API_KEY", "").strip()
    if not key:
        raise SpeechCredentialsError("NOVITA_API_KEY is not set")
    return key


def require_api_key() -> None:
    _api_key()


def _frame_rms(frame: bytes) -> float:
    samples = array.array("h")
    samples.frombytes(frame)
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


def pcm_to_wav(pcm: bytes, sample_rate: int = _SAMPLE_RATE_HZ) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return buf.getvalue()


class Segmenter:
    """Energy VAD that turns a PCM16/16 kHz stream into utterance segments.

    feed(bytes) -> list of completed segments (PCM bytes); flush() -> the open
    segment, if it holds enough voiced audio. Pure and synchronous (unit-tested
    without any network)."""

    def __init__(self) -> None:
        self._buf = b""
        self._hist: deque = deque(maxlen=150)                 # rms of the last ~3 s (noise floor)
        self._noise = 0.0
        self._n = 0
        self._recent: deque = deque(maxlen=5)                 # voiced flags of the last frames
        self._preroll: deque = deque(maxlen=max(1, int(_PREROLL_MS // _FRAME_MS)))
        self._seg: List[bytes] = []
        self._seg_rms: List[float] = []
        self._voiced = 0
        self._silence_run = 0
        self.in_speech = False
        self._end_frames = max(1, int(_END_SILENCE_MS // _FRAME_MS))
        self._trail_frames = max(0, int(_TRAIL_KEEP_MS // _FRAME_MS))
        self._min_voiced = max(1, int(_MIN_SPEECH_MS // _FRAME_MS))
        self._max_frames = max(10, int(_MAX_SEGMENT_S * 1000 // _FRAME_MS))
        self._cut_window = max(5, int(_CUT_SEARCH_S * 1000 // _FRAME_MS))

    def _is_voiced(self, rms: float) -> bool:
        return rms > max(_MIN_RMS, self._noise * _NOISE_FACTOR)

    def _update_noise(self, rms: float) -> None:
        # Noise floor = 10th percentile of recent frame energy: gaps between
        # words keep it at background level during speech, while a constant
        # background (fan, traffic) raises it so it stops counting as voice.
        self._hist.append(rms)
        self._n += 1
        if self._n % 5 == 0 or len(self._hist) < 25:
            srt = sorted(self._hist)
            self._noise = srt[len(srt) // 10] if len(srt) >= 25 else 0.0

    def _finish(self, keep_frames: int) -> Optional[bytes]:
        frames = self._seg[:keep_frames]
        voiced = self._voiced
        self._seg, self._seg_rms = [], []
        self._voiced = 0
        self._silence_run = 0
        self.in_speech = False
        self._recent.clear()
        if voiced < self._min_voiced or not frames:
            return None
        return b"".join(frames)

    def _process(self, frame: bytes) -> Optional[bytes]:
        rms = _frame_rms(frame)
        self._update_noise(rms)
        voiced = self._is_voiced(rms)
        self._recent.append(voiced)
        if not self.in_speech:
            self._preroll.append((frame, rms))
            if sum(self._recent) >= _ONSET_FRAMES:
                self.in_speech = True
                self._seg = [f for f, _ in self._preroll]
                self._seg_rms = [r for _, r in self._preroll]
                self._voiced = sum(1 for _, r in self._preroll if self._is_voiced(r))
                self._preroll.clear()
                self._silence_run = 0
            return None
        self._seg.append(frame)
        self._seg_rms.append(rms)
        if voiced:
            self._voiced += 1
            self._silence_run = 0
        else:
            self._silence_run += 1
        if self._silence_run >= self._end_frames:
            keep = len(self._seg) - self._silence_run + self._trail_frames
            return self._finish(keep)
        if len(self._seg) >= self._max_frames:
            # Forced cut at the quietest frame of the last few seconds; the
            # remainder (still speech) starts the next segment — no overlap,
            # so nothing is transcribed twice.
            lo = max(1, len(self._seg) - self._cut_window)
            cut = min(range(lo, len(self._seg)), key=lambda i: self._seg_rms[i]) + 1
            rest, rest_rms = self._seg[cut:], self._seg_rms[cut:]
            done_voiced = sum(1 for r in self._seg_rms[:cut] if self._is_voiced(r))
            out_frames = self._seg[:cut]
            self._seg, self._seg_rms = rest, rest_rms
            self._voiced = sum(1 for r in rest_rms if self._is_voiced(r))
            self._silence_run = 0
            return b"".join(out_frames) if done_voiced >= self._min_voiced else None
        return None

    def feed(self, data: bytes) -> List[bytes]:
        self._buf += data
        out: List[bytes] = []
        while len(self._buf) >= _FRAME_BYTES:
            frame, self._buf = self._buf[:_FRAME_BYTES], self._buf[_FRAME_BYTES:]
            seg = self._process(frame)
            if seg:
                out.append(seg)
        return out

    def flush(self) -> Optional[bytes]:
        if not self.in_speech:
            return None
        return self._finish(len(self._seg))


# One keep-alive client per event loop (connections stay warm across sessions).
_clients: Dict[int, httpx.AsyncClient] = {}


def _client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    c = _clients.get(id(loop))
    if c is None or c.is_closed:
        c = httpx.AsyncClient(timeout=_REQUEST_TIMEOUT_S,
                              limits=httpx.Limits(max_connections=16, max_keepalive_connections=8))
        _clients[id(loop)] = c
    return c


async def transcribe_wav(wav: bytes, language_code: str, *, client: Optional[httpx.AsyncClient] = None,
                         stats: Optional[dict] = None) -> str:
    """One bounded, retried transcription request. Returns the text ("" for
    silence). Raises TranscriptionError after the final failed attempt."""
    headers = {"Authorization": f"Bearer {_api_key()}"}
    lang = _LANG_HEADER.get(language_code, "")
    if lang:
        headers["language"] = lang
    c = client or _client()
    last = "unknown error"
    for attempt in range(_MAX_ATTEMPTS):
        if stats is not None:
            stats["requests"] = stats.get("requests", 0) + 1
            if attempt:
                stats["retries"] = stats.get("retries", 0) + 1
        try:
            r = await c.post(_ASR_URL, headers=headers,
                             data={"model": _ASR_MODEL, "response_format": "json"},
                             files={"file": ("utterance.wav", wav, "audio/wav")},
                             timeout=_REQUEST_TIMEOUT_S)
            if r.status_code == 200:
                body = r.json()
                if isinstance(body, dict) and "text" in body:
                    return " ".join(str(body.get("text") or "").split())
                last = f"unexpected response shape: {str(body)[:120]}"
            else:
                last = f"HTTP {r.status_code}: {r.text[:160]}"
                if r.status_code in (400, 401, 403, 404, 413, 422):
                    break  # not retryable
        except (httpx.TimeoutException, httpx.TransportError) as e:
            last = f"{type(e).__name__}: {e}"
        except ValueError as e:
            last = f"bad JSON: {e}"
        if attempt + 1 < _MAX_ATTEMPTS:
            await asyncio.sleep(_RETRY_BACKOFF_S[min(attempt, len(_RETRY_BACKOFF_S) - 1)])
    raise TranscriptionError(last)


async def stream_transcripts(audio_chunks: AsyncIterator[bytes], language_code: str, *,
                             transcribe=None) -> AsyncIterator[dict]:
    """Yield /ws/voice events ({"type": "final"|"error", ...}) for a live
    PCM16/16 kHz audio stream. `transcribe(wav, language_code, stats=...)` is
    injectable for offline tests."""
    require_api_key()  # loud SpeechCredentialsError before any audio is consumed
    if language_code not in SUPPORTED_LANGUAGES:
        language_code = "en-IN"
    transcribe = transcribe or transcribe_wav
    seg = Segmenter()
    sem = asyncio.Semaphore(_CONCURRENCY)
    results: Dict[int, Optional[str]] = {}   # seq -> text ("" skipped) / None = failed
    ready = asyncio.Event()
    tasks: List[asyncio.Task] = []
    pending_slots = asyncio.Semaphore(_MAX_PENDING)
    stats: dict = {"segments": 0, "audio_s": 0.0, "requests": 0, "retries": 0, "failures": 0, "lat": []}
    next_seq = 0
    feed_state = {"done": False, "capped": False}

    async def run_one(seq: int, pcm: bytes, closed_at: float) -> None:
        try:
            async with sem:
                try:
                    text = await transcribe(pcm_to_wav(pcm), language_code, stats=stats)
                    results[seq] = text
                except TranscriptionError as e:
                    stats["failures"] += 1
                    logger.warning("[stt] segment %d failed: %s", seq, str(e)[:200])
                    results[seq] = None
                stats["lat"].append(time.monotonic() - closed_at)
        finally:
            pending_slots.release()
            ready.set()

    async def submit(pcm: bytes) -> None:
        nonlocal next_seq
        await pending_slots.acquire()  # backpressure: bounded in-flight segments
        stats["segments"] += 1
        stats["audio_s"] += len(pcm) / 2 / _SAMPLE_RATE_HZ
        tasks.append(asyncio.create_task(run_one(next_seq, pcm, time.monotonic())))
        next_seq += 1

    async def feed() -> None:
        total = 0
        try:
            async for chunk in audio_chunks:
                if not chunk:
                    continue
                total += len(chunk)
                if total / 2 / _SAMPLE_RATE_HZ > _MAX_SESSION_AUDIO_S:
                    feed_state["capped"] = True
                    break
                for pcm in seg.feed(chunk):
                    await submit(pcm)
            tail = seg.flush()
            if tail:
                await submit(tail)
        finally:
            feed_state["done"] = True
            ready.set()

    feed_task = asyncio.create_task(feed())
    emitted = 0
    deadline: Optional[float] = None
    try:
        while True:
            while emitted in results:
                text = results.pop(emitted)
                emitted += 1
                if text is None:
                    yield {"type": "error", "message": "Part of the recording could not be transcribed. Please try again."}
                elif text:
                    yield {"type": "final", "text": text}
            if feed_state["done"]:
                if feed_task.done() and feed_task.exception() is not None:
                    raise feed_task.exception()
                if emitted >= next_seq:
                    break
                if deadline is None:
                    deadline = time.monotonic() + _FINAL_WAIT_S
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    logger.warning("[stt] final wait exceeded; %d segment(s) not delivered", next_seq - emitted)
                    yield {"type": "error", "message": "Speech recognition timed out for the last part of the recording."}
                    break
            ready.clear()
            if emitted in results or (feed_state["done"] and emitted >= next_seq):
                continue
            try:
                await asyncio.wait_for(ready.wait(), timeout=0.5)
            except asyncio.TimeoutError:
                pass
        if feed_state["capped"]:
            yield {"type": "error", "message": "Recording limit reached — please stop and start a new recording."}
    finally:
        feed_task.cancel()
        for t in tasks:
            t.cancel()
        await asyncio.gather(feed_task, *tasks, return_exceptions=True)
        lat = sorted(stats["lat"])
        p50 = lat[len(lat) // 2] if lat else 0.0
        logger.info("[stt] session done lang=%s segments=%d audio_s=%.1f requests=%d retries=%d failures=%d "
                    "seg_latency_p50=%.2fs", language_code, stats["segments"], stats["audio_s"],
                    stats["requests"], stats["retries"], stats["failures"], p50)
