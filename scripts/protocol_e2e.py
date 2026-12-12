#!/usr/bin/env python3
"""Live protocol tests for /ws/chat, /ws/voice and /exotel/ws (synthetic data).

Run inside the backend container (Sarvam key, websockets, EXOTEL_WS_TOKEN):
    docker cp scripts/protocol_e2e.py ts-backend:/tmp/ && \
    docker exec ts-backend python /tmp/protocol_e2e.py [chat|voice|exotel|all]

* chat   — typed conversation with the Novita-backed TextChatSession until
           the incident is submitted and the closing briefing arrives.
* voice  — standalone STT (Novita, MiniMax asr-1.0 via Novita): synthesised
           Hindi and English lines streamed as browser PCM; expects one
           {"type":"final"} transcript per utterance (no partials).

PROXY=https://srv1702669.hstgr.cloud runs the same checks through the public
HTTPS/WSS ingress instead of the internal proxy.
* exotel — Exotel AgentStream emulation: unauthenticated stream rejected; an
           authenticated stream (8 kHz PCM16 media frames, locale via
           custom_parameters) gets the spoken greeting back as media frames,
           a caller line, and an agent reply. NO real phone call is placed.
"""
import asyncio
import audioop
import base64
import json
import os
import sys
import time
import urllib.request

import websockets

sys.path.insert(0, "/app")
from severity_engine.sarvam_speech import BulbulStream  # noqa: E402

PROXY = os.environ.get("PROXY", "http://proxy")
WSBASE = PROXY.replace("http", "ws", 1)
results = []


def check(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS" if cond else "FAIL"), "-", name, "" if cond else f"[{str(detail)[:300]}]")


def ticket(scope):
    req = urllib.request.Request(f"{PROXY}/api/ws-ticket", data=json.dumps({"scope": scope}).encode(), method="POST",
                                 headers={"content-type": "application/json", "origin": PROXY})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)["ticket"]


async def synth(text, lang, speaker, rate):
    tts = BulbulStream(language_code=lang, speaker=speaker)
    try:
        pcm24 = b"".join([c async for c in tts.speak(text)])
    finally:
        await tts.close()
    return audioop.ratecv(pcm24, 2, 1, 24000, rate, None)[0]


async def test_chat():
    lines = ["Hi, I need help, my car hit a motorcycle near a petrol pump",
             "One person is injured, the biker",
             "No one is trapped",
             "No fire",
             "Yes, please submit"]
    async with websockets.connect(f"{WSBASE}/ws/chat?ticket={ticket('chat')}", max_size=None) as ws:
        replies, submitted, timings = [], False, []
        async def recv_until_listening(t0):
            nonlocal submitted
            first = None
            while True:
                ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=60))
                t = ev.get("type")
                if t == "assistant_text":
                    first = first or time.time() - t0
                    replies.append(ev["text"])
                    print("   bot:", ev["text"][:200])
                elif t == "request_location":
                    await ws.send(json.dumps({"type": "location_result", "requestId": ev["requestId"],
                                              "lat": 26.1445, "lng": 91.7362, "label": "Synthetic test location"}))
                elif t == "submitted":
                    submitted = True
                    await ws.send(json.dumps({"type": "dispatch_update", "services": {
                        "ambulance": {"name": "Synthetic 108 Post A", "etaMinutes": 9}}}))
                elif t == "status" and ev.get("state") == "listening":
                    return first
        await recv_until_listening(time.time())  # greeting
        for line in lines:
            print("   user:", line)
            t0 = time.time()
            await ws.send(json.dumps({"type": "user_text", "text": line}))
            timings.append(round(await recv_until_listening(t0) or -1, 2))
            if submitted and len(replies) >= 3 and any("two hours" in r.lower() for r in replies):
                break
        check(f"/ws/chat: Novita conversation submitted the incident (reply s: {timings})", submitted, replies[-3:])
        check("/ws/chat: closing briefing delivered, chat stays open", any("two hours" in r.lower() for r in replies), replies[-2:])
    # Server sends one {"type":"error"} frame, then closes with 4401.
    async with websockets.connect(f"{WSBASE}/ws/chat?ticket=forged.ticket") as ws:
        first = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
        try:
            await asyncio.wait_for(ws.recv(), timeout=5)
            code = None
        except websockets.ConnectionClosed as e:
            code = e.rcvd.code if e.rcvd else None
    check("/ws/chat: forged ticket rejected (error frame + close 4401)", first.get("type") == "error" and code == 4401, (first, code))


async def _stt_once(text, locale, speaker, expect):
    pcm = await synth(text, locale, speaker, 16000)
    async with websockets.connect(f"{WSBASE}/ws/voice?locale={locale}&ticket={ticket('voice')}", max_size=None) as ws:
        for off in range(0, len(pcm), 640):
            await ws.send(pcm[off:off + 640])
            await asyncio.sleep(0.02)
        t_end = time.time()
        for _ in range(50):
            await ws.send(b"\x00\x00" * 320)
            await asyncio.sleep(0.02)
        await ws.send("__end__")
        finals, errors = [], []
        try:
            async for msg in ws:
                ev = json.loads(msg)
                if ev.get("type") == "final":
                    finals.append((round(time.time() - t_end, 2), ev["text"]))
                elif ev.get("type") == "error":
                    errors.append(ev.get("message"))
        except websockets.ConnectionClosed:
            pass
    print(f"   {locale} finals:", finals, errors or "")
    check(f"/ws/voice: Novita final transcript ({locale})",
          finals and not errors and any(any(w in t.lower() for w in expect) for _, t in finals), (finals, errors))


async def test_voice():
    await _stt_once("मेरी गाड़ी का टायर पंक्चर हो गया है और मैं हाईवे पर फँसा हूँ", "hi-IN", "shubh", ["टायर", "पंक्चर", "tyre", "puncture"])
    await _stt_once("A bus has overturned near the Jalukbari flyover and people are trapped inside.", "en-IN", "priya", ["overturned", "trapped"])


async def test_exotel():
    token = os.environ.get("EXOTEL_WS_TOKEN", "")
    try:
        async with websockets.connect(f"{WSBASE}/exotel/ws?locale=hi-IN") as ws:
            await asyncio.wait_for(ws.recv(), timeout=5)
            check("/exotel/ws: unauthenticated stream rejected", False, "socket stayed open")
    except websockets.ConnectionClosed as e:
        check("/exotel/ws: unauthenticated stream rejected (1008)", e.rcvd and e.rcvd.code == 1008, e)

    caller = await synth("हेलो, मेरी कार एक बस से टकरा गई है", "hi-IN", "priya", 8000)
    sid = "synthetic-stream-1"
    async with websockets.connect(f"{WSBASE}/exotel/ws?token={token}", max_size=None) as ws:
        await ws.send(json.dumps({"event": "connected"}))
        await ws.send(json.dumps({"event": "start", "stream_sid": sid, "start": {
            "call_sid": "synthetic-call", "from": "+910000000000", "to": "+910000000001",
            "custom_parameters": {"locale": "hi-IN"},
            "media_format": {"encoding": "raw/slin", "sample_rate": "8000", "channels": 1}}}))
        got = {"media": 0, "first_media_after_speech": None, "clear": 0}
        t_end = None

        async def reader():
            async for msg in ws:
                ev = json.loads(msg)
                if ev.get("event") == "media":
                    got["media"] += 1
                    if t_end and got["first_media_after_speech"] is None:
                        got["first_media_after_speech"] = round(time.time() - t_end, 2)
                elif ev.get("event") == "clear":
                    got["clear"] += 1
        rt = asyncio.create_task(reader())
        await asyncio.sleep(14)  # greeting plays (sent as media frames)
        greeting_frames = got["media"]
        chunk = 0
        for off in range(0, len(caller), 320):  # 20 ms @ 8 kHz PCM16
            chunk += 1
            await ws.send(json.dumps({"event": "media", "stream_sid": sid, "media": {
                "chunk": chunk, "timestamp": str(chunk * 20), "payload": base64.b64encode(caller[off:off + 320]).decode()}}))
            await asyncio.sleep(0.02)
        t_end = time.time()
        for _ in range(75):
            chunk += 1
            await ws.send(json.dumps({"event": "media", "stream_sid": sid, "media": {
                "chunk": chunk, "timestamp": str(chunk * 20), "payload": base64.b64encode(b"\x00" * 320).decode()}}))
            await asyncio.sleep(0.02)
        for _ in range(200):
            if got["first_media_after_speech"] is not None:
                break
            await asyncio.sleep(0.1)
        await ws.send(json.dumps({"event": "stop", "stream_sid": sid, "stop": {"reason": "synthetic end"}}))
        await asyncio.sleep(1)
        rt.cancel()
    check(f"/exotel/ws: greeting streamed as 8 kHz media frames ({greeting_frames})", greeting_frames > 10, got)
    check(f"/exotel/ws: agent replied to caller audio ({got['first_media_after_speech']} s after speech end)",
          got["first_media_after_speech"] is not None, got)


async def main(which):
    if which in ("chat", "all"):
        await test_chat()
    if which in ("voice", "all"):
        await test_voice()
    if which in ("exotel", "all"):
        await test_exotel()
    print(f"\n{sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "all")))
