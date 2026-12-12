#!/usr/bin/env python3
"""Live end-to-end voice test: real Sarvam STT/TTS + real Novita reasoning,
through the stack's nginx, exactly as the browser drives /ws/dispatcher.

No microphone: the caller's lines are synthesised with Sarvam Bulbul
(caller voice ≠ agent voice), resampled to the browser's 16 kHz PCM16 and
streamed in real time in 20 ms frames, only while the agent is listening
(the browser's mic gate). Synthetic scenario only — no real person or place.

Run inside the backend container (it has the Sarvam key + websockets):
    deploy/ts.sh exec -T backend python /app/scripts/voice_e2e.py hi-IN
    (or mount the script; see SELF_HOSTED_DEPLOYMENT.md)

Measures per caller turn:
    stt_final_s   end of caller speech → server transcript event
    reply_s       end of caller speech → first agent audio byte
                  (STT finalisation + Novita reasoning + tools + TTS first chunk)
and prints the backend's own [latency] breakdown lines afterwards.
"""
import asyncio
import audioop  # stdlib (deprecated in 3.13; this image is 3.12)
import json
import os
import sys
import time
import urllib.request

import websockets

sys.path.insert(0, "/app")
from severity_engine.sarvam_speech import BulbulStream  # noqa: E402

PROXY = os.environ.get("PROXY", "http://proxy")
LOCALE = sys.argv[1] if len(sys.argv) > 1 else "hi-IN"

SCRIPTS = {
    "hi-IN": [
        "हेलो, यहाँ एक एक्सीडेंट हो गया है, मेरी कार एक ट्रक से टकरा गई है",
        "दो लोग घायल हैं",
        "नहीं, कोई फँसा हुआ नहीं है",
        "नहीं, आग नहीं लगी है",
        "हाँ, सब सही है, रिपोर्ट भेज दीजिए",
        "हाँ",
        "जी हाँ, ठीक है",
    ],
    "en-IN": [
        "Hello, there has been an accident, my car collided with a truck",
        "Two people are injured",
        "No, nobody is trapped",
        "No, there is no fire",
        "Yes, that is correct, please submit the report",
        "Yes",
        "Yes, that's right",
    ],
    "as-IN": [
        "নমস্কাৰ, ইয়াত এটা দুৰ্ঘটনা হৈছে, মোৰ গাড়ী এখন ট্ৰাকৰ সৈতে খুন্দা খাইছে",
        "দুজন মানুহ আঘাতপ্ৰাপ্ত হৈছে",
        "নাই, কোনো আবদ্ধ হৈ থকা নাই",
        "নাই, জুই লগা নাই",
        "হয়, সকলো শুদ্ধ, ৰিপৰ্ট পঠিয়াই দিয়ক",
        "হয়",
        "হয়, ঠিক আছে",
    ],
}
# Caller voices (different from the agent's). Assamese callers are synthesised
# in Hindi script-free Bengali-Assamese text via the hi voice only if as-IN TTS
# is unavailable; see below.
CALLER_SPEAKER = {"hi-IN": "priya", "en-IN": "shubh", "as-IN": "priya"}
TTS_LANG_FOR_CALLER = {"hi-IN": "hi-IN", "en-IN": "en-IN", "as-IN": "bn-IN"}


async def synth(text: str) -> bytes:
    tts = BulbulStream(language_code=TTS_LANG_FOR_CALLER[LOCALE], speaker=CALLER_SPEAKER[LOCALE])
    try:
        pcm24 = b"".join([c async for c in tts.speak(text)])
    finally:
        await tts.close()
    pcm16k, _ = audioop.ratecv(pcm24, 2, 1, 24000, 16000, None)
    return pcm16k


def ticket() -> str:
    req = urllib.request.Request(f"{PROXY}/api/ws-ticket", data=b'{"scope":"dispatcher"}', method="POST",
                                 headers={"content-type": "application/json", "origin": PROXY})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)["ticket"]


async def main() -> int:
    lines = SCRIPTS[LOCALE]
    t0 = time.time()
    audio = [await synth(t) for t in lines]
    print(f"[harness] synthesised {len(audio)} caller lines in {time.time() - t0:.1f}s")

    ws_url = PROXY.replace("http", "ws", 1) + f"/ws/dispatcher?locale={LOCALE}&ticket={ticket()}"
    turns, state = [], {"status": None, "submitted": False, "complete": False, "audio_bytes": 0,
                        "agent_text": [], "user_text": [], "tts_text": [], "events": []}
    listening = asyncio.Event()
    marks = {}

    async with websockets.connect(ws_url, max_size=None, open_timeout=15) as ws:
        async def reader():
            async for msg in ws:
                now = time.time()
                if isinstance(msg, bytes):
                    state["audio_bytes"] += len(msg)
                    if "speech_end" in marks and "first_audio" not in marks:
                        marks["first_audio"] = now
                    continue
                ev = json.loads(msg)
                t = ev.get("type")
                state["events"].append(t)
                if t == "status":
                    state["status"] = ev.get("state")
                    if ev.get("state") == "listening":
                        listening.set()
                    else:
                        listening.clear()
                elif t == "transcript":
                    if ev.get("role") == "user":
                        state["user_text"].append(ev.get("text"))
                        if "speech_end" in marks and "stt_final" not in marks:
                            marks["stt_final"] = now
                    else:
                        state["agent_text"].append(ev.get("text"))
                        print(f"   agent: {ev.get('text')}")
                elif t == "tts_text":
                    state["tts_text"].append(ev.get("text"))
                    print(f"   agent (text fallback): {ev.get('text')}")
                elif t == "request_location":
                    await ws.send(json.dumps({"type": "location_result", "requestId": ev.get("requestId"),
                                              "lat": 26.1445, "lng": 91.7362,
                                              "label": "Synthetic test location, Guwahati"}))
                elif t == "submitted":
                    state["submitted"] = True
                    print("   [submitted]", json.dumps(ev.get("incident"), ensure_ascii=False)[:300])
                    await asyncio.sleep(1.0)
                    await ws.send(json.dumps({"type": "dispatch_update", "services": {
                        "ambulance": {"name": "Synthetic 108 Post A", "etaMinutes": 9},
                        "hospital": {"name": "Synthetic General Hospital", "etaMinutes": 14},
                        "police": {"name": "Synthetic Police Station", "etaMinutes": 11}}}))
                elif t == "call_complete":
                    state["complete"] = True
                    return
                elif t == "error":
                    print("   [error]", ev)

        rtask = asyncio.create_task(reader())
        silence = b"\x00\x00" * 320  # 20 ms @16 kHz
        for i, pcm in enumerate(audio):
            try:
                await asyncio.wait_for(listening.wait(), timeout=60)
            except asyncio.TimeoutError:
                break
            if state["submitted"] or rtask.done():
                break
            await asyncio.sleep(0.3)
            marks.clear()
            print(f"[caller {i + 1}] {lines[i]}")
            for off in range(0, len(pcm), 640):
                await ws.send(pcm[off:off + 640])
                await asyncio.sleep(0.02)
            marks["speech_end"] = time.time()
            # trailing silence so Saaras' server-side VAD closes the segment
            for _ in range(60):
                if not listening.is_set() and state["status"] != "listening":
                    break
                await ws.send(silence)
                await asyncio.sleep(0.02)
            for _ in range(400):
                if "first_audio" in marks or state["tts_text"] or rtask.done():
                    break
                await asyncio.sleep(0.05)
            turn = {"turn": i + 1,
                    "stt_final_s": round(marks["stt_final"] - marks["speech_end"], 2) if "stt_final" in marks else None,
                    "reply_s": round(marks["first_audio"] - marks["speech_end"], 2) if "first_audio" in marks else None}
            turns.append(turn)
            print(f"   timing: {turn}")
        try:
            await asyncio.wait_for(rtask, timeout=90)
        except asyncio.TimeoutError:
            rtask.cancel()

    ok_turns = [t for t in turns if t["reply_s"] is not None]
    summary = {
        "locale": LOCALE, "turns": turns, "submitted": state["submitted"], "call_complete": state["complete"],
        "agent_audio_seconds": round(state["audio_bytes"] / 2 / 24000, 1), "tts_text_fallbacks": len(state["tts_text"]),
        "median_reply_s": sorted(t["reply_s"] for t in ok_turns)[len(ok_turns) // 2] if ok_turns else None,
        "median_stt_final_s": (sorted(t["stt_final_s"] for t in turns if t["stt_final_s"] is not None) or [None])[
            len([t for t in turns if t["stt_final_s"] is not None]) // 2] if turns else None,
    }
    print("SUMMARY " + json.dumps(summary, ensure_ascii=False))
    return 0 if state["submitted"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
