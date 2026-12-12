"""
voice_stream.py — standalone streaming speech-to-text for /ws/voice, backed by
Sarvam Saaras v3 (self-hosted migration 2026-12; previously Google Cloud
Speech-to-Text V2 / Chirp 2).

Consumes an async stream of raw PCM16/16kHz/mono audio chunks (from the
/ws/voice FastAPI WebSocket in app.py), forwards them to Saaras over the SAME
streaming client the voice dispatchers use (sarvam_speech.SaarasStream), and
yields the /ws/voice protocol events unchanged:

    {"type": "interim", "text": ...}   (not produced — see below)
    {"type": "final",   "text": ...}   one per Saaras utterance segment

Protocol difference vs. Chirp, honestly stated: Saaras in VAD mode emits only
FINAL transcripts per detected utterance segment (no word-by-word partials),
so this stream never emits "interim" events. The browser already treats
interim results as optional (it appends finals to the description), so the
client contract is unchanged — the user just sees each phrase appear when the
speaker pauses rather than word by word.

End of audio: Saaras finalizes a segment when its VAD sees silence. When the
client signals end-of-audio mid-phrase, a short tail of silence is streamed so
the last segment is finalized, then the stream waits (bounded) for the
remaining transcript before ending — the same "don't drop the last utterance"
guarantee the Chirp bridge provided.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import AsyncIterator

from .sarvam_speech import SaarasStream, SarvamCredentialsError, require_api_key

logger = logging.getLogger("voice_stream")

# Saaras v3 languages exposed on /ws/voice. en-IN / hi-IN were the Chirp
# bridge's languages; as-IN is added because Saaras supports it (verified live).
SUPPORTED_LANGUAGES = ("en-IN", "hi-IN", "as-IN")

_SAMPLE_RATE_HZ = 16000
_TAIL_SILENCE_S = float(os.environ.get("VOICE_STT_TAIL_SILENCE_S", "1.2"))
_FINAL_WAIT_S = float(os.environ.get("VOICE_STT_FINAL_WAIT_S", "4.0"))
_QUIET_AFTER_FINAL_S = 1.0


# Kept for app.py's error handling (the Chirp bridge raised this name).
SpeechCredentialsError = SarvamCredentialsError


async def stream_transcripts(audio_chunks: AsyncIterator[bytes], language_code: str) -> AsyncIterator[dict]:
    """Yield /ws/voice transcript events for the given PCM16/16kHz audio."""
    require_api_key()  # loud SpeechCredentialsError before any audio is consumed
    if language_code not in SUPPORTED_LANGUAGES:
        language_code = "en-IN"
    stt = SaarasStream(language_code)
    events: "asyncio.Queue[dict]" = asyncio.Queue()
    audio_done = asyncio.Event()
    received_audio = False
    speech_open = False  # Saaras VAD: speech started and not yet ended
    owed = 0             # END_SPEECH seen, transcript not yet received (arrives after)

    async def feed() -> None:
        nonlocal received_audio
        try:
            async for chunk in audio_chunks:
                if chunk:
                    received_audio = True
                    await stt.send_audio(chunk)
            if received_audio:
                # Stream a tail of silence (real-time paced, 100 ms chunks) so
                # Saaras's VAD closes and finalizes any in-progress segment.
                silence = b"\x00\x00" * (_SAMPLE_RATE_HZ // 10)
                for _ in range(int(_TAIL_SILENCE_S * 10)):
                    await stt.send_audio(silence)
                    await asyncio.sleep(0.1)
        finally:
            audio_done.set()

    async def pump() -> None:
        while True:
            ev = await stt.get_event(timeout=0.5)
            if ev is not None:
                await events.put(ev)

    feed_task = asyncio.create_task(feed())
    pump_task = asyncio.create_task(pump())
    try:
        deadline = None
        last_activity = asyncio.get_event_loop().time()
        while True:
            try:
                ev = await asyncio.wait_for(events.get(), timeout=0.25)
            except asyncio.TimeoutError:
                ev = None
            now = asyncio.get_event_loop().time()
            if ev is not None:
                last_activity = now
                kind = ev.get("kind")
                if kind == "transcript":
                    owed = max(0, owed - 1)
                    yield {"type": "final", "text": ev["text"]}
                elif kind == "speech_start":
                    speech_open = True
                elif kind == "speech_end":
                    speech_open = False
                    owed += 1
                elif kind == "failed":
                    yield {"type": "error", "message": "Speech recognition connection failed. Please try again."}
                    break
            if audio_done.is_set():
                if not received_audio:
                    break
                if deadline is None:
                    deadline = now + _FINAL_WAIT_S
                # Done once no segment is open and things have gone quiet, or
                # at the hard deadline (never hang the client).
                if (not speech_open and owed == 0 and now - last_activity >= _QUIET_AFTER_FINAL_S) or now >= deadline:
                    break
    finally:
        for t in (feed_task, pump_task):
            t.cancel()
        await asyncio.gather(feed_task, pump_task, return_exceptions=True)
        await stt.close()
