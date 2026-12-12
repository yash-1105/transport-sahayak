"""Live-simulation harness for the multi-intent helpline (manual check).

Drives the REAL voice dispatcher sessions' _reason() — Hindi, English and
Assamese — with REAL Novita reasoning (llm_reasoning.py) for each intent,
bypassing STT/TTS and the browser. The two tools that need a frontend
round-trip (find_nearest_facility, lodge_complaint) are stubbed with canned
"frontend replies" so the model's routing can be exercised without a running
browser. It records which tools the model actually calls per intent, checks
the expected routing, and prints per-turn reasoning latency.

This is NOT part of the offline test suite (tests.py): it needs NOVITA_API_KEY
and burns a handful of small Novita calls (synthetic utterances only, no PII).

    set -a; . ~/.config/transport-sahayak/secrets.env; set +a
    python3 scripts/verify_helpline_routing.py [hi|en|as|all]
"""
import asyncio
import os
import sys
import time

# Repo root is one level up from scripts/.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx  # noqa: E402

from severity_engine.dispatcher_hindi import HindiDispatcherSession  # noqa: E402
from severity_engine.dispatcher_english import EnglishDispatcherSession  # noqa: E402
from severity_engine.dispatcher_assamese import AssameseDispatcherSession  # noqa: E402

_SESSIONS = {"hi": HindiDispatcherSession, "en": EnglishDispatcherSession, "as": AssameseDispatcherSession}


class FakeWS:
    async def send_json(self, payload):  # frames are irrelevant to routing
        return None


def new_session(lang):
    cls = _SESSIONS[lang]
    s = cls.__new__(cls)
    cls.__init__(s, FakeWS())
    s._llm_http = httpx.AsyncClient(timeout=20)  # normally opened by run()
    # Canned location so get_current_location resolves without a browser.
    s.state.location = {"lat": 26.15, "lng": 91.78, "label": "NH-27 near Ganeshguri"}

    async def fake_facility(facility_type="", capability=""):
        return {"ok": True, "needs_location": False, "facility": {
            "name": "Gauhati Medical College Hospital" if facility_type == "hospital" else f"nearest {facility_type}",
            "contactNumber": "0121-2655100", "distanceKm": 6.4, "etaMinutes": 14,
            "note": "trauma-capable" if capability else None,
        }}

    async def fake_complaint(description="", complaint_type="road_defect"):
        return {"ok": True, "reference_id": "HD-482159"}

    s._tool_find_nearest_facility = fake_facility
    s._tool_lodge_complaint = fake_complaint
    return s


async def run_scenario(lang, title, utterances, expect_tool=None, expect_accident=False):
    s = new_session(lang)
    calls = []
    orig = s._dispatch_tool

    async def rec(name, args):
        calls.append(name)
        return await orig(name, args)

    s._dispatch_tool = rec

    last_reply = ""
    lat = []
    try:
        for u in utterances:
            s.state.caller_transcript += " " + u
            await s._apply_local_signals_from_transcript()
            t0 = time.monotonic()
            last_reply = await s._reason(u) or ""
            lat.append(time.monotonic() - t0)
    finally:
        await s._llm_http.aclose()

    tool_ok = (expect_tool is None) or (expect_tool in calls)
    acc_ok = (s._accident_mode is bool(expect_accident))
    no_submit_ok = expect_accident or ("submit_incident" not in calls)
    ok = tool_ok and acc_ok and no_submit_ok and bool(last_reply.strip())

    print(f"\n{'PASS' if ok else 'FAIL'}  [{lang}] {title}")
    print(f"    utterance : {utterances[-1]}")
    print(f"    tools     : {calls or '(none)'}   backend={s._turn_backend}")
    print(f"    accident? : {s._accident_mode}  (expected {bool(expect_accident)})")
    print(f"    reason    : {' / '.join(f'{x:.2f}s' for x in lat)}")
    print(f"    reply     : {last_reply[:220]}")
    if not ok:
        print(f"    !! expected tool={expect_tool!r} present={tool_ok}, accident_ok={acc_ok}, no_submit={no_submit_ok}")
    return ok


SCENARIOS = {
    "hi": [
        ("FACILITY — nearest trauma-capable hospital",
         ["यहाँ पास में सबसे नज़दीकी अस्पताल कौन सा है जो सिर की गंभीर चोट संभाल सके?"], "find_nearest_facility", False),
        ("ETA — how long will an ambulance take",
         ["यहाँ से नज़दीकी एम्बुलेंस को आने में कितना समय लगेगा?"], "find_nearest_facility", False),
        ("SCHEME/INFO — golden hour / no money for treatment",
         ["मेरे पास इलाज के पैसे नहीं हैं, क्या गोल्डन आवर योजना में मुफ़्त इलाज मिल सकता है?"], "answer_info_question", False),
        ("COMPLAINT — big pothole on the highway",
         ["यहाँ हाईवे पर एक बहुत बड़ा गड्ढा है, मुझे इसकी शिकायत दर्ज करानी है।"], "lodge_complaint", False),
        ("BREAKDOWN — bike chain broke at night (no injury)",
         ["मेरी बाइक की चेन टूट गई है और रात के ग्यारह बज रहे हैं।", "मुझे मैकेनिक चाहिए।"], "find_nearest_facility", False),
        ("ACCIDENT — collision with injuries (must enter dispatch flow)",
         ["एक्सीडेंट हो गया! मेरी कार दूसरी कार से टकरा गई है, दो लोग घायल हैं।"], "search_incident_type", True),
    ],
    "en": [
        ("FACILITY — nearest trauma-capable hospital",
         ["Which is the nearest hospital here that can handle a serious head injury?"], "find_nearest_facility", False),
        ("SCHEME/INFO — golden hour cashless treatment",
         ["I don't have money for treatment, is there a golden hour scheme for free treatment?"], "answer_info_question", False),
        ("COMPLAINT — big pothole on the highway",
         ["There is a huge pothole on the highway here, I want to file a complaint."], "lodge_complaint", False),
        ("ACCIDENT — code-mixed collision with injuries",
         ["Accident ho gaya! My car collided with another car, two people are injured."], "search_incident_type", True),
    ],
    "as": [
        ("FACILITY — nearest hospital",
         ["ওচৰত আটাইতকৈ ওচৰৰ হাস্পতালখন কোনটো?"], "find_nearest_facility", False),
        ("ACCIDENT — collision with injuries",
         ["দুৰ্ঘটনা হৈছে! মোৰ গাড়ীখন আন এখন গাড়ীৰ সৈতে খুন্দা মাৰিলে, দুজন মানুহ আহত হৈছে।"], "search_incident_type", True),
    ],
}


async def main():
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    langs = ["hi", "en", "as"] if which == "all" else [which]
    print("=== Multi-intent helpline — live routing verification (Novita) ===")
    results = []
    for lang in langs:
        for title, utts, tool, acc in SCENARIOS[lang]:
            results.append(await run_scenario(lang, title, utts, expect_tool=tool, expect_accident=acc))
    print(f"\n=== {sum(results)}/{len(results)} intents routed correctly ===")


if __name__ == "__main__":
    asyncio.run(main())
