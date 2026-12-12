"""Guardrail tests — determinism + cost. Run: python tests.py"""
from severity_engine import engine, classifier, severity, local_extract

def check(name, cond):
    print(("PASS" if cond else "FAIL"), "-", name)
    assert cond, name

# determinism: same input -> identical output 100x
a = engine.assess({"subType": "Head-On Collision"}, {"roadBlocked": True}, {"km": 196})
for _ in range(100):
    b = engine.assess({"subType": "Head-On Collision"}, {"roadBlocked": True}, {"km": 196})
    assert a == b
check("deterministic over 100 runs", True)

# operator selection never uses LLM
o = engine.assess({"subType": "Rear-End Collision"}, {}, {"km": 10})
check("operator dropdown -> no LLM", o["llmUsed"] is False and o["severity"] == "MEDIUM")

# hard override -> CRITICAL
o = engine.assess({"subType": "Rear-End Collision"}, {"casualties": 25}, None)
check("25 casualties -> CRITICAL override", o["severity"] == "CRITICAL")

# BLEVE always critical
rec = classifier._find_exact("LPG / CNG Tanker Fire \u2013 BLEVE Risk")
check("BLEVE record present", rec is not None)
s = severity.compute(rec, {})
check("BLEVE -> CRITICAL", s.label == "CRITICAL")

# hazmat floors at HIGH
o = engine.assess({"subType": "Side-Swipe Collision"}, {"hazmat": True}, None)
check("hazmat floors >= HIGH", o["severityScore"] >= 3)

# state labeling (Guwahati corridor is entirely Assam)
o = engine.assess({"subType": "Head-On Collision"}, {}, {"km": 20})
labels = " ".join(a["label"] for a in o["agencies"])
check("Assam police labeled in the Guwahati corridor", "Assam Police" in labels)

# cost: batch of 50, 45 selected + 5 vague, no key -> 0 actual LLM calls (key absent)
calls = 0
for i in range(45):
    if engine.assess({"subType": "Rear-End Collision"}, {}, None)["llmUsed"]:
        calls += 1
for i in range(5):
    if engine.assess({"description": "xyzzy something unclear"}, {}, None)["llmUsed"]:
        calls += 1
check("no spurious LLM calls when key absent", calls == 0)

# local extraction (no LLM) catches fire dispatch from free text alone — the
# original bug: a confidently-matched "Car vs. Car Collision" record with no
# FIRE in its baseline agencies must still get FIRE when the text says so.
o = engine.assess({"description": "Car collided with car and now there is fire"}, {}, {"km": 40})
check("local extraction dispatches FIRE from free text, no LLM needed",
      any(a["code"] == "FIRE" for a in o["agencies"]) and o["llmUsed"] is False)

# negation suppresses false positives on both sides of the hazard word
sig = local_extract.extract_signals_locally(
    "Truck accident, the fire has already been extinguished, no one trapped inside"
)
check("negation suppresses fire and entrapment", sig["fire"] is False and sig["entrapment"] is False)

# ── #6: widened local extraction (worded counts, zero-fill, vitals) ───────────
_ex = local_extract.extract_signals_locally
check("worded casualty count (EN): 'two people injured' -> 2",
      _ex("two people injured in the crash")["estimatedCasualties"] == 2)
check("worded casualty count (HI): 'दो लोग घायल' -> 2",
      _ex("दो लोग घायल हैं")["estimatedCasualties"] == 2)
check("worded vehicle count (HI): 'तीन गाड़ियाँ' -> 3",
      _ex("तीन गाड़ियाँ आपस में टकरा गईं")["estimatedVehiclesInvolved"] == 3)
check("'a couple of cars' -> 2 vehicles (approximate worded number)",
      _ex("a couple of cars collided")["estimatedVehiclesInvolved"] == 2)
check("bare 'a car'/'a truck' is NOT counted (keeps the two-vehicle override intact)",
      _ex("a car hit a truck")["estimatedVehiclesInvolved"] is None)
check("zero-fill (EN): 'no one is hurt' -> casualties 0 + bleeding ruled out",
      _ex("no one is hurt, just some damage")["estimatedCasualties"] == 0
      and _ex("no one is hurt")["flag_determinations"].get("Heavy bleeding") is False)
check("zero-fill (HI): 'सब ठीक हैं, कोई घायल नहीं' -> casualties 0",
      _ex("सब ठीक हैं, कोई घायल नहीं")["estimatedCasualties"] == 0)
check("negated hazard is DISCUSSED-and-ruled-out: 'there is no fire' -> Fire False (not absent)",
      _ex("there is no fire")["flag_determinations"].get("Fire") is False)
check("Hindi negated fire 'आग नहीं लगी' -> Fire ruled out, fire signal stays False (regression)",
      _ex("आग नहीं लगी")["flag_determinations"].get("Fire") is False
      and _ex("आग नहीं लगी")["fire"] is False)
check("vital: 'the driver is unconscious' -> Conscious False",
      _ex("the driver is unconscious")["flag_determinations"].get("Conscious") is False)
check("vital: 'he is breathing normally' -> Breathing True",
      _ex("he is breathing normally")["flag_determinations"].get("Breathing") is True)
check("vital: 'bleeding heavily' -> Heavy bleeding True; 'no bleeding' -> False",
      _ex("she is bleeding heavily")["flag_determinations"].get("Heavy bleeding") is True
      and _ex("there is no bleeding")["flag_determinations"].get("Heavy bleeding") is False)
check("un-mentioned flags stay absent from determinations (never guessed)",
      "Trapped" not in _ex("a minor scratch on the bumper")["flag_determinations"]
      and "Fire" not in _ex("a minor scratch on the bumper")["flag_determinations"])

# common paraphrasing is caught via synonym normalization + TF-IDF blend, not
# just exact keyword overlap
o = engine.assess({"description": "The truck flipped over on the curve near km 60"}, {}, None)
check("paraphrase 'flipped over' classifies as a rollover", "Rollover" in o["subType"])

# hazmat detection from free text alone floors severity at HIGH, same as the
# existing explicit-signal test above, but sourced from the local extractor
o = engine.assess({"description": "Tanker is leaking gas near the bridge, strong toxic smell"}, {}, None)
check("local hazmat detection floors severity >= HIGH", o["severityScore"] >= 3)

# multi-vehicle collisions must always get TOWING + POLICE dispatched, even
# when the matched taxonomy record's own baseline agencies list omits them --
# a real gap: a 4-vehicle collision-with-fire report got AMBULANCE/POLICE/
# FIRE but no TOWING, even though wrecked vehicles blocking the road are the
# norm for any multi-vehicle incident, across every subtype, not an exception.
o = engine.assess({"subType": "Rear-End Collision"}, {"vehiclesInvolved": 4, "fire": True}, None)
check("multi-vehicle collision always gets TOWING dispatched",
      any(a["code"] == "TOWING" for a in o["agencies"]))

# any confirmed casualty implies medical response, regardless of what the
# matched record's baseline agencies say (some property-damage-only subtypes
# omit AMBULANCE by default since none was assumed until reported)
o = engine.assess({"subType": "Mob Blocking Highway / Road Roko"}, {"casualties": 2}, None)
check("any casualty always gets AMBULANCE dispatched",
      any(a["code"] == "AMBULANCE" for a in o["agencies"]))

# classifier.py originally had zero Hindi awareness at all -- any Hindi report
# scored 0 token overlap on every record (Devanagari never matches the
# English-only index) and fell through to an arbitrary placeholder record
# regardless of what was actually described. hindi_glossary.json fixes this;
# these check real understanding survives (non-zero, non-placeholder matches
# across distinct categories), not just that it doesn't crash.
r = classifier.classify({"description": "ड्राइवर को दिल का दौरा पड़ गया है, वह बेहोश है"})
check("Hindi cardiac-arrest description classifies correctly",
      r.record is not None and "Cardiac" in r.record["subType"])

r = classifier.classify({"description": "सड़क पर हाथी आ गया और बाइक से टकरा गया"})
check("Hindi elephant-strike description classifies correctly",
      r.record is not None and "Elephant" in r.record["subType"])

o = engine.assess({"description": "दो गाड़ियों की टक्कर हो गई है और आग लग गई।"}, {}, None)
check("Hindi collision+fire description still dispatches FIRE via local hazard extraction",
      any(a["code"] == "FIRE" for a in o["agencies"]))

# regression test for a real reported bug: "गाड़ी की गाड़ी के साथ टक्कर हो गई और आग लग गई"
# ("a car collided with a car and a fire erupted") classified as "Dhaba / Roadside Shop Fire
# Spreading to Highway" instead of a vehicle-to-vehicle collision -- root cause was translating
# गाड़ी/वाहन to the plural "vehicles" (which only matches Car vs. Car Collision's cause text,
# 1x weight) instead of the singular "car" (which is literally that record's entire subType,
# 2x weight), and टक्कर to the overloaded "struck" (shared across ~8 unrelated "X Struck"
# subtypes) instead of "hit"/"collided" (the record's own cause-text vocabulary). Confirmed via
# testing that the identical failure mode reproduces with an English paraphrase ("Two cars
# collided...now there is a fire" -> also wrong before some phrasings dodge it by luck), so this
# was never Hindi-exclusive -- it was corpus-vocabulary-specific, just consistently exposed by
# the dictionary's original word choices.
r = classifier.classify({"description": "गाड़ी की गाड़ी के साथ टक्कर हो गई और आग लग गई।"})
check("Hindi car-vs-car + fire description classifies as a vehicle collision, not a fire record",
      r.record is not None and "Car" in r.record["subType"] and "Collision" in r.record["subType"])

# Hindi/English parity: the same real-world scenario, described in either language, should land
# on the same subType (or at minimum a record from the same category) -- this is the actual bar
# for "understands all incident types in Hindi", checked automatically rather than by spot check.
PARITY_CASES = [
    ("ड्राइवर को दिल का दौरा पड़ गया है, वह बेहोश है",
     "The driver had a heart attack and is unconscious"),
    ("सड़क पर हाथी आ गया और बाइक से टकरा गया",
     "An elephant came onto the road and hit a motorcycle"),
    ("गाड़ी की गाड़ी के साथ टक्कर हो गई और आग लग गई।",
     "A car hit another car and caught fire"),
]
for hi, en in PARITY_CASES:
    r_hi = classifier.classify({"description": hi})
    r_en = classifier.classify({"description": en})
    st_hi = r_hi.record["subType"] if r_hi.record else None
    st_en = r_en.record["subType"] if r_en.record else None
    check(f"Hindi/English parity: {en!r} -> same subType ({st_hi!r} == {st_en!r})",
          st_hi == st_en)

# Vehicle-pair override in the voice dispatcher's incident search: a caller
# naming both a car and a truck must never be recorded as "Car vs. Car"
# (real reported bug: "मेरी कार की ट्रक से टक्कर हो गई" -> Car vs. Car
# Collision, because that record's keyword-stuffed cause text out-scores the
# correct Truck vs. Car record in plain keyword overlap).
from severity_engine.dispatcher_live import _mentioned_vehicle_types, _find_vehicle_pair_subtype
m = _mentioned_vehicle_types("मेरी कार की ट्रक से टक्कर हो गई।")
check("Hindi car+truck mention detected as two vehicle types", m == {"car", "truck"})
check("car+truck pair resolves to the Truck vs. Car subtype",
      "Truck vs. Car" in (_find_vehicle_pair_subtype(m) or ""))
check("English 'car collided with a truck' detects both types",
      _mentioned_vehicle_types("car collided with a truck") == {"car", "truck"})
check("'सरकार' (government) never false-matches 'कार'",
      _mentioned_vehicle_types("सरकार की मदद चाहिए") == set())
check("'cargo' never false-matches 'car'",
      _mentioned_vehicle_types("cargo truck accident") == {"truck"})

# Same-vehicle-type-twice override (real reported bug: a Hindi caller saying
# "मेरी कार दूसरी कार से टकरा गई" -- car collided with ANOTHER car, same type
# both times -- got asked to confirm the incident type instead of it being
# recorded immediately, because _mentioned_vehicle_types dedupes "car"+"car"
# into a single-element set that the two-distinct-type override above can
# never fire on, so it fell through entirely to classify()'s fuzzy scoring).
from severity_engine.dispatcher_live import (
    _vehicle_type_mention_counts, _mentions_collision, _find_same_type_subtype,
)
check("same type named twice is counted, not deduped",
      _vehicle_type_mention_counts("मेरी कार किसी दूसरी कार से टकरा गई") == {"car": 2})
check("a single passing mention is NOT counted as twice",
      _vehicle_type_mention_counts("मेरी कार खराब हो गई").get("car", 0) == 1)
check("Hindi collision verb (टकरा) detected", _mentions_collision("मेरी कार टकरा गई"))
check("a non-collision phrase (breakdown) has no collision signal",
      not _mentions_collision("मेरी कार खराब हो गई"))
check("taxonomy has a same-type record for car", _find_same_type_subtype("car") == "Car vs. Car Collision")
check("taxonomy has no same-type record for auto-rickshaw (must not invent one)",
      _find_same_type_subtype("auto-rickshaw") is None)

import asyncio
from severity_engine.dispatcher_live import DispatcherSession, DispatcherState

class _FakeWS:
    async def send_json(self, payload):
        pass

async def _search(desc):
    s = DispatcherSession.__new__(DispatcherSession)
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _FakeWS()
    s.state = DispatcherState(language="hi-IN")
    result = await s._tool_search_incident_type(desc)
    return result, s.state.sub_type

for desc in [
    "मेरी कार किसी दूसरी कार से टकरा गई",
    "एक कार ने मेरी कार को टक्कर मार दी",
    "my car collided with another car",
]:
    result, applied = asyncio.run(_search(desc))
    check(f"Hindi/English same-type override auto-applies Car vs. Car for {desc!r}",
          applied == "Car vs. Car Collision" and result.get("lowConfidence") is False)

result, applied = asyncio.run(_search("मेरी कार की ट्रक से टक्कर हो गई।"))
check("two-distinct-type override (car+truck) still resolves and is unaffected by the same-type override",
      "Truck vs. Car" in applied)

import logging as _logging
from contextlib import asynccontextmanager as _acm
from types import SimpleNamespace

class _FakeLive:
    def __init__(self):
        self.turns = []
        self.closed = False
    async def send_client_content(self, turns=None, turn_complete=True):
        self.turns.append(turns.parts[0].text)
    async def close(self):
        self.closed = True

class _RecordingWS:
    def __init__(self):
        self.sent = []
        self.bytes_sent = []
    async def send_json(self, payload):
        self.sent.append(payload)
    async def send_bytes(self, data):
        self.bytes_sent.append(data)

# ── dispatch_briefing.py: every responder section is mandatory, never omitted ──
# Real reported bug: the spoken English briefing was sometimes incomplete --
# a service missing from the dispatch_update payload (one match failed, or
# it just wasn't relevant) silently OMITTED that entire section instead of
# saying it was unavailable. _responder_facts_en must now ALWAYS return
# exactly 5 lines (ambulance, fire, towing, trauma centre, police, in that
# order), real data or an explicit "currently unavailable" line, never a
# gap. (Hindi's _responder_facts_hi is untouched and still has the old
# omit-if-missing behavior -- this fix is English-only per instruction.)
from severity_engine.dispatch_briefing import _CLOSING_EN, _responder_facts_en

_full_services = {
    "ambulance": {"name": "108 Post — Ganeshguri", "etaMinutes": 26, "distanceKm": 18.2},
    "fire": {"name": "Fire Post — Six Mile", "etaMinutes": 36, "distanceKm": 22.0},
    "towing": {"name": "Recovery Post — Maligaon", "etaMinutes": 23, "distanceKm": 15.1},
    "hospital": {"name": "Ganga Amrit Hospital", "etaMinutes": 18, "distanceKm": 12.4},
    "police": {"name": "Jorabat PS", "etaMinutes": 12, "distanceKm": 7.0},
}
_full_facts = _responder_facts_en(_full_services)
check("_responder_facts_en returns exactly 5 lines when all services are present",
      len(_full_facts) == 5)
# ETA phrasing simplified (2026-07): ambulance/fire/towing lines state just the
# estimated time -- no "responds from {location}" origin -- while still being
# "notified" and stating an "approximately N minutes" estimate. Hospital/police
# still name their DESTINATION facility (trauma centre / notified station).
check("_responder_facts_en drops the origin location for ambulance/fire/towing (states just the estimated time)",
      not any(loc in _full_facts[i] for i, loc in enumerate(["Ganeshguri", "Six Mile", "Maligaon"]))
      and all("notified" in _full_facts[i].lower() and "approximately" in _full_facts[i].lower()
              and str(eta) in _full_facts[i]
              for i, eta in [(0, 26), (1, 36), (2, 23)]))
check("_responder_facts_en still names the destination facility for the trauma centre and police station",
      "trauma centre" in _full_facts[3].lower() and "Ganga Amrit Hospital" in _full_facts[3]
      and "Jorabat PS" in _full_facts[4])

_partial_facts = _responder_facts_en({
    "ambulance": {"name": "108 Post — Ganeshguri", "etaMinutes": 26, "distanceKm": 18.2},
    # fire, towing, hospital, police all missing
})
check("_responder_facts_en STILL returns exactly 5 lines when only 1 of 5 services is present",
      len(_partial_facts) == 5)
check("_responder_facts_en announces missing services as 'currently unavailable', never omitted",
      [
          "unavailable" in _partial_facts[1].lower(),  # fire
          "unavailable" in _partial_facts[2].lower(),  # towing
          "unavailable" in _partial_facts[3].lower(),  # trauma centre
          "unavailable" in _partial_facts[4].lower(),  # police
      ] == [True, True, True, True])

_no_facts = _responder_facts_en(None)
check("_responder_facts_en returns exactly 5 'currently unavailable' lines when NO dispatch data ever arrived",
      len(_no_facts) == 5 and all("unavailable" in f.lower() for f in _no_facts))

# Hindi ETA phrasing simplified the same way (drop "{location} से आएगी" origin);
# Hindi keeps its omit-if-missing behavior (only present services get a line).
from severity_engine.dispatch_briefing import _responder_facts_hi
_hi_facts = _responder_facts_hi(_full_services)
check("_responder_facts_hi drops the origin location for ambulance/fire/towing but keeps 'सूचित' + 'लगभग' estimate",
      len(_hi_facts) == 5
      and "Ganeshguri" not in _hi_facts[0] and "से आएगी" not in _hi_facts[0]
      and "सूचित कर दिया गया है" in _hi_facts[0] and "लगभग" in _hi_facts[0]
      and "Ganga Amrit Hospital" in _hi_facts[3])

check("_CLOSING_EN (English-only) is trimmed to exactly the 3 mandatory closing sections "
      "(2-hour follow-up, callback-if-missed, polite close)",
      len(_CLOSING_EN) == 3
      and "two hours" in _CLOSING_EN[0].lower()
      and "call this helpline again" in _CLOSING_EN[1].lower()
      and "disconnect" in _CLOSING_EN[2].lower() and "take care" in _CLOSING_EN[2].lower())

import re
# ── English voice dispatcher (dispatcher_english.py) — 2026-12 migration ──
# Gemini Live (native audio) + Gemini Flash/Google Cloud TTS briefing were
# REMOVED. English now runs the proven Hindi pipeline (Saaras v3 en-IN STT →
# Novita reasoning → Bulbul v3 en-IN TTS) as a data-only subclass of
# HindiDispatcherSession: same run loop, barge-in, fast path, tools, gated
# submit and briefing machinery; only the language pack differs. These tests
# replace the english_briefing.py / Gemini-Live lifecycle tests, whose code no
# longer exists.
from severity_engine import dispatcher_english as _en
from severity_engine import dispatcher_hindi as _dh0

_en_sess = _en.EnglishDispatcherSession(_RecordingWS())
check("#EN session wiring: en-IN state, Saaras en-IN, Bulbul en-IN (Indian English voice), Novita voice_en task",
      _en_sess.state.language == "en-IN"
      and _en_sess._stt.__class__.__name__ == "SaarasStream" and _en_sess._stt._language == "en-IN"
      and _en_sess._tts.__class__.__name__ == "BulbulStream" and _en_sess._tts._language == "en-IN"
      and _en_sess._tts._speaker == _en._EN_TTS_SPEAKER
      and _en_sess._llm_task == "voice_en"
      and isinstance(_en_sess, _dh0.HindiDispatcherSession))
check("#EN both generation configs use the ENGLISH system prompt (not Hindi)",
      "English" in _en_sess._gen_config.system_instruction
      and _en_sess._gen_config.system_instruction == _en_sess._briefing_config.system_instruction
      and not any('ऀ' <= ch <= 'ॿ' for ch in _en_sess._gen_config.system_instruction[:400]))
_en_prompt = _en._english_system_prompt()
_op_keys = ("search_incident_type", "search_incident_categories", "update_form_field", "submit_incident",
            "find_nearest_facility", "lodge_complaint", "answer_info_question", "next_question",
            "fast_track", "tone_reminder", "get_current_location", "SYSTEM UPDATE")
_hi_prompt = _dh0._hindi_system_prompt()
check("#EN prompt keeps every operational instruction the Hindi prompt has (tool / control-field parity)",
      all((k in _en_prompt) == (k in _hi_prompt) for k in _op_keys)
      and all(k in _en_prompt for k in ("submit_incident", "next_question", "fast_track"))
      and "estimate" in _en_prompt.lower())
check("#EN canonical-question KEY SET is identical to Hindi's (same deterministic sequencing)",
      set(_en._EN_CANONICAL_QUESTIONS) == set(_dh0._CANONICAL_QUESTIONS))
check("#EN canonical questions are English questions (Latin script, end with '?')",
      all(q.strip().endswith("?") and not any('ऀ' <= ch <= 'ॿ' for ch in q)
          for q in _en._EN_CANONICAL_QUESTIONS.values()))
check("#EN opening line spells the helpline digit-by-digit (no raw '1033' for TTS to misread)",
      "1033" not in _en._EN_OPENING_LINE and "one zero three three" in _en._EN_OPENING_LINE)
check("#EN language pack never leaks into Hindi (Hindi class attributes are the original constants)",
      _dh0.HindiDispatcherSession._L_OPENING_LINE is _dh0._HINDI_OPENING_LINE
      and _dh0.HindiDispatcherSession._L_CANONICAL_QUESTIONS is _dh0._CANONICAL_QUESTIONS
      and _dh0.HindiDispatcherSession._language_code == "hi-IN"
      and _dh0.HindiDispatcherSession._llm_task == "voice_hi")

def _en_fast_path():
    s = _en.EnglishDispatcherSession(_RecordingWS())
    s.state.location = {"lat": 26.15, "lng": 91.78, "label": "x"}
    s.state.description = "car crash"
    s.state.category = "Vehicle Collisions"; s.state.sub_type = "Car vs. Car Collision"
    s._accident_mode = True
    composed = s._compose_single_round_reply("", {"update_form_field"})
    return composed
_en_composed = _en_fast_path()
check("#EN single-round fast path composes an English ack + the canonical English next question",
      _en_composed is not None and _en_composed.endswith("?")
      and any(_en_composed.startswith(a) for a in _en._EN_FAST_ACK_NEUTRAL + _en._EN_FAST_ACK_CRITICAL)
      and any(_en_composed.endswith(q) for q in _en._EN_CANONICAL_QUESTIONS.values()))

_en_sess._last_opener = "Okay..."
check("#EN render_for_speech strips a repeated English opener",
      not _en_sess._render_for_speech("Okay... one more thing.").startswith("Okay..."))
check("#EN ambulance latch regex matches English (and Hindi-accented) mentions",
      bool(_en._EN_AMBULANCE_RE.search("please send an Ambulance")) and not _en._EN_AMBULANCE_RE.search("my car broke down"))
_en_interim = _en_sess._interim_dispatch_line(["ambulance", "fire"])
check("#EN interim dispatch line: empathy first, 'arranging', never 'dispatched'/'on the way'/ETA (hard rules 1/2/5)",
      _en_interim.startswith("Oh") and "arranging an ambulance and the fire service" in _en_interim
      and not re.search(r"dispatched|on (its|the) way|minutes", _en_interim.lower()))

async def _en_briefing_flow():
    s = _en.EnglishDispatcherSession.__new__(_en.EnglishDispatcherSession)
    s.state = DispatcherState(language="en-IN")
    s._ws_send_lock = asyncio.Lock(); s.websocket = _RecordingWS()
    s._dispatch_ready = asyncio.Event(); s._dispatch_ready.set()
    s._dispatch_info = {"ambulance": {"name": "108 Post", "etaMinutes": 12, "distanceKm": 6.0}}
    s._ended = asyncio.Event(); s._turn_stats = {}; s._briefing_config = object()
    order = []
    async def fake_speak(text, *_a, **_kw): order.append(("speak", text)); return True
    async def fake_agent_turn(instruction, config=None): order.append(("agent_turn", instruction, config))
    s._speak_or_fallback = fake_speak; s._agent_turn = fake_agent_turn
    await s._deliver_dispatch_briefing()
    return order, s
_en_order, _en_bs = asyncio.run(_en_briefing_flow())
check("#EN closing briefing: English hold line first, then ONE briefing turn built from the en-IN instruction "
      "(responder ETA as an estimate, briefing config), then call_complete",
      _en_order[0] == ("speak", _en._EN_HOLD_LINE)
      and _en_order[1][0] == "agent_turn" and _en_order[1][2] is _en_bs._briefing_config
      and "approximately" in _en_order[1][1].lower() and "12" in _en_order[1][1]
      and {"type": "call_complete"} in _en_bs.websocket.sent)

# Every WebSocket send is serialized through _ws_send_lock (keepalive frames
# racing TTS audio frames on the same socket would interleave / raise).
class _ConcurrencyDetectingWS:
    """Fails a send if another send is already in flight on this same fake
    connection -- simulates the real risk (frame interleaving / a
    concurrent-write exception) without needing a real ASGI WebSocket."""
    def __init__(self):
        self.busy = False
        self.violation = False
        self.completed = []
    async def _send(self, kind):
        if self.busy:
            self.violation = True
        self.busy = True
        try:
            await asyncio.sleep(0.02)
        finally:
            self.busy = False
        self.completed.append(kind)
    async def send_json(self, payload):
        await self._send("json")
    async def send_bytes(self, data):
        await self._send("bytes")

async def _concurrent_sends_are_serialized_by_the_lock():
    s = DispatcherSession.__new__(DispatcherSession)
    s.websocket = _ConcurrencyDetectingWS()
    s._ws_send_lock = asyncio.Lock()
    await asyncio.gather(
        s._safe_send_json({"type": "keepalive"}),
        *(s._safe_send_bytes(b"\x00" * 8192) for _ in range(3)),
    )
    return not s.websocket.violation and len(s.websocket.completed) == 4

check("concurrent keepalive + audio sends are serialized by _ws_send_lock, never interleaved",
      asyncio.run(_concurrent_sends_are_serialized_by_the_lock()))

# #2 (Hindi): the closing-briefing delivery speaks the fixed hold line FIRST,
# before generating/speaking the main ETA briefing turn, to fill the gap.
async def _hindi_briefing_speaks_hold_line_first():
    from severity_engine import dispatcher_hindi as dh
    s = dh.HindiDispatcherSession.__new__(dh.HindiDispatcherSession)
    s.state = DispatcherState(language="hi-IN")
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _RecordingWS()
    s._dispatch_ready = asyncio.Event(); s._dispatch_ready.set()
    s._dispatch_info = None
    s._ended = asyncio.Event()  # not set -> proceed
    s._turn_stats = {}
    s._briefing_config = None
    order = []
    async def fake_speak(text, *_a, **_kw):
        order.append(("speak", text)); return True
    async def fake_agent_turn(instruction, config=None):
        order.append(("agent_turn", instruction))
    s._speak_or_fallback = fake_speak
    s._agent_turn = fake_agent_turn
    await s._deliver_dispatch_briefing()
    return (
        len(order) >= 2
        and order[0] == ("speak", dh._HINDI_HOLD_LINE)
        and order[1][0] == "agent_turn"
        and {"type": "call_complete"} in s.websocket.sent
    )
check("Hindi briefing speaks the hold line first, then the ETA briefing turn (#2)",
      asyncio.run(_hindi_briefing_speaks_hold_line_first()))

# ── Incident-type transcript backstop + implied vehicle count ─────────────────
# Real reported bug: the caller described a car-on-car collision, the model
# recorded the DESCRIPTION but never called search_incident_type, then asked
# "what kind of incident was it?". Flags and counts already had a rule-first
# transcript backstop for exactly this model-forgetting; incident type now
# has the same one. And when the vehicle overrides fire, the caller has by
# definition named two vehicles -- so the count is recorded too, instead of
# the agent asking "how many vehicles?" right after being told.

async def _backstop_sets_type_and_vehicles():
    s = DispatcherSession.__new__(DispatcherSession)
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _FakeWS()
    s.state = DispatcherState(language="hi-IN")
    s.state.caller_transcript = " मेरी कार दूसरी कार से टकरा गई है।"
    await s._apply_local_signals_from_transcript()
    return s.state.sub_type == "Car vs. Car Collision" and s.state.vehicles_involved == 2

async def _backstop_ignores_gibberish():
    s = DispatcherSession.__new__(DispatcherSession)
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _FakeWS()
    s.state = DispatcherState(language="hi-IN")
    s.state.caller_transcript = " हैलो, सुनिए"
    await s._apply_local_signals_from_transcript()
    return s.state.sub_type is None

async def _backstop_never_overrides_existing_type():
    s = DispatcherSession.__new__(DispatcherSession)
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _FakeWS()
    s.state = DispatcherState(language="hi-IN")
    s.state.sub_type = "Head-On Collision"
    s.state.category = "Vehicle Collisions"
    s.state.caller_transcript = " मेरी कार दूसरी कार से टकरा गई है।"
    await s._apply_local_signals_from_transcript()
    return s.state.sub_type == "Head-On Collision"

async def _implied_count_never_overwrites_caller_number():
    s = DispatcherSession.__new__(DispatcherSession)
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _FakeWS()
    s.state = DispatcherState(language="hi-IN")
    s.state.vehicles_involved = 3
    await s._tool_search_incident_type("कार की ट्रक से टक्कर हो गई")
    return s.state.vehicles_involved == 3

check("transcript backstop sets incident type + implied vehicle count without any tool call",
      asyncio.run(_backstop_sets_type_and_vehicles()))
check("transcript backstop stays silent on non-incident chatter",
      asyncio.run(_backstop_ignores_gibberish()))

# Symptom words must never determine incident TYPE (real reported bug: the
# caller answering "चार लोग घायल हैं" -- four people injured -- got the
# incident classified as "Injured Wild Animal on Road – Active Rescue" at
# confidence 0.87, because घायल→"injured" was the only scoring token and that
# record is the only subType containing it; symptoms describe the aftermath
# of ANY incident, so they carry zero type signal and are now stopwords).
for injury_only in ["चार लोग घायल हैं", "4 people injured", "हताहत हुए हैं"]:
    r = classifier.guess(injury_only)
    check(f"injury-only answer {injury_only!r} never classifies confidently",
          r.get("subType") is None or r.get("lowConfidence") is True)
# ...but the records that contained symptom words are still findable by
# their real distinguishing words.
check("wild-animal rescue still classifies from a real animal description",
      classifier.guess("a wild animal is injured on the road and needs rescue")["subType"]
      == "Injured Wild Animal on Road – Active Rescue")
check("dense fog still classifies",
      classifier.guess("dense fog zero visibility on the highway")["subType"]
      == "Dense Fog / Zero Visibility")

async def _symptom_only_tool_call_applies_nothing():
    s = DispatcherSession.__new__(DispatcherSession)
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _FakeWS()
    s.state = DispatcherState(language="hi-IN")
    result = await s._tool_search_incident_type("चार लोग घायल हैं")
    return s.state.sub_type is None and result.get("lowConfidence") is True

async def _backstop_recovers_type_from_full_transcript_after_injury_answer():
    # The exact reported sequence: injury answer classifies nothing, but the
    # full transcript (which contains the actual collision description) does.
    s = DispatcherSession.__new__(DispatcherSession)
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _FakeWS()
    s.state = DispatcherState(language="hi-IN")
    await s._tool_search_incident_type("चार लोग घायल हैं")
    s.state.caller_transcript = " मेरी कार दूसरी कार से टकरा गई है। हाँ, चार लोग घायल हैं।"
    await s._apply_local_signals_from_transcript()
    return s.state.sub_type == "Car vs. Car Collision" and s.state.vehicles_involved == 2

check("search_incident_type on a symptom-only answer applies no type",
      asyncio.run(_symptom_only_tool_call_applies_nothing()))
check("backstop recovers the correct type from the full transcript after an injury answer",
      asyncio.run(_backstop_recovers_type_from_full_transcript_after_injury_answer()))
check("transcript backstop never overrides an already-recorded incident type",
      asyncio.run(_backstop_never_overrides_existing_type()))
check("implied vehicle count never overwrites the caller's own number",
      asyncio.run(_implied_count_never_overwrites_caller_number()))

# #6 backstop integration: zero/negation fill and vitals from the narrative flow
# into state (casualties=0, flags_discussed) so the deterministic next_question
# stops asking about them; and the two-vehicle override still beats a singular
# worded count now that count extraction runs AFTER classification.
async def _backstop_zero_and_negation_drop_questions():
    s = DispatcherSession.__new__(DispatcherSession)
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _FakeWS()
    s.state = DispatcherState(language="en-IN")
    s.state.category = "Vehicle Collisions"
    s.state.sub_type = "Car vs. Car Collision"
    s.state.description = "two cars bumped"
    s.state.location = {"lat": 1, "lng": 1, "label": "x"}
    s.state.vehicles_involved = 2
    s.state.caller_transcript = " Two cars bumped, no one is hurt and there is no fire."
    await s._apply_local_signals_from_transcript()
    missing = s._compute_still_missing()
    return (s.state.casualties == 0
            and "Fire" in s.state.flags_discussed and "Fire" not in s.state.flags
            and not any("injured" in m or "fire" in m for m in missing))

async def _backstop_override_beats_singular_worded_count():
    s = DispatcherSession.__new__(DispatcherSession)
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _FakeWS()
    s.state = DispatcherState(language="hi-IN")
    s.state.caller_transcript = " एक कार दूसरी कार से टकरा गई।"
    await s._apply_local_signals_from_transcript()
    return s.state.vehicles_involved == 2 and s.state.sub_type == "Car vs. Car Collision"

async def _backstop_single_vehicle_narrative_still_counts():
    s = DispatcherSession.__new__(DispatcherSession)
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _FakeWS()
    s.state = DispatcherState(language="en-IN")
    s.state.caller_transcript = " One car broke down on the shoulder."
    await s._apply_local_signals_from_transcript()
    return s.state.vehicles_involved == 1

check("backstop: 'no one hurt / no fire' -> casualties 0 + Fire marked discussed, dropping both questions",
      asyncio.run(_backstop_zero_and_negation_drop_questions()))
check("backstop: 'one car hit another car' -> 2 vehicles (override beats singular 'one', count extracted last)",
      asyncio.run(_backstop_override_beats_singular_worded_count()))
check("backstop: a genuine single-vehicle narrative ('one car broke down') still records 1",
      asyncio.run(_backstop_single_vehicle_narrative_still_counts()))

# ── Hindi single-round fast path ──────────────────────────────────────────────
# Latency: a tool-using Hindi turn used to cost TWO sequential Gemini round
# trips; the fast path composes "model's acknowledgment + code-appended
# canonical question" and skips the second one. The question is appended by
# CODE from the deterministic next_question, so it structurally cannot wander
# off-list -- but only when every guard holds; anything unprovable falls back
# to the second round (see _compose_single_round_reply).
from severity_engine.dispatcher_hindi import (
    _CANONICAL_QUESTIONS,
    _FAST_ACK_NEUTRAL,
    _FAST_ACK_CRITICAL,
    HindiDispatcherSession,
)
from severity_engine.dispatcher_live import (
    DEFAULT_REQUIRED_FIELDS,
    REQUIRED_FIELDS,
)

# Coverage: every hint _compute_still_missing can emit -- both the per-field
# INDIVIDUAL hints (partial-group case) AND the per-group COMBINED hints
# (all-missing case) -- must have a canonical Hindi phrasing, or the Hindi fast
# path silently disables for it. REQUIRED_FIELDS is now a list of GROUPS.
_all_groups = [g for groups in REQUIRED_FIELDS.values() for g in groups] + DEFAULT_REQUIRED_FIELDS
_needed_hints = set()
for _g in _all_groups:
    _needed_hints.update(item["hint"] for item in _g["fields"])
    if "combined" in _g:
        _needed_hints.add(_g["combined"])
_uncovered = sorted(h for h in _needed_hints if h not in _CANONICAL_QUESTIONS)
check(f"every REQUIRED_FIELDS hint (individual + combined) has a canonical Hindi question (uncovered: {_uncovered})",
      not _uncovered)

# #1: combined question when ALL of a group's fields are missing; the group
# dissolves to individual questions (for just the remaining fields) once some
# are already filled -- and it must produce the same sequence in EN and HI.
def _sess_for(category, language="en-IN", **state):
    s = DispatcherSession.__new__(DispatcherSession)
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _FakeWS()
    s.state = DispatcherState(language=language)
    s.state.category = category
    s.state.sub_type = "X"
    s.state.description = "x"
    s.state.location = {"lat": 1, "lng": 1, "label": "x"}
    for k, v in state.items():
        setattr(s.state, k, v)
    return s

_s_all = _sess_for("Vehicle Collisions")
check("#1 all-missing group -> ONE combined question (count + injury + trapped)",
      _s_all._compute_still_missing()[0]
      == "how many vehicles were involved, and whether anyone is injured or trapped")
check("#1 EN and HI produce the SAME next_question sequence for the same state",
      _sess_for("Vehicle Collisions", language="hi-IN")._compute_still_missing()
      == _s_all._compute_still_missing())
# casualties=0 (a KNOWN, non-critical value) exercises the partial-group path
# without tripping the #1 injury fast-track -- casualties > 0 would (correctly)
# skip all remaining secondary questions, so it can't be used as a neutral
# "already-filled" field here.
_s_partial = _sess_for("Vehicle Collisions", vehicles_involved=2, casualties=0)
_m_partial = _s_partial._compute_still_missing()
check("#1 partially-filled group -> individual question for the remainder, no re-ask, no combined",
      "how many vehicles were involved, and whether anyone is injured or trapped" not in _m_partial
      and "how many vehicles were involved" not in _m_partial   # vehicles already known -> not re-asked
      and "how many people are injured" not in _m_partial       # casualties already known -> not re-asked
      and "whether anyone is trapped" in _m_partial)
check("#1 fire+hazmat group asks the combined fire/hazmat question when both are undiscussed",
      "whether there is any fire or a hazardous-material leak" in _m_partial)
# #2 pruning: a medical case is never asked for a vehicle count.
check("#2 Medical & Casualty never asks how many vehicles",
      all("vehicle" not in m for m in _sess_for("Medical & Casualty")._compute_still_missing()))
# The combined question flows through the Hindi fast path verbatim from code.
_hi_all = HindiDispatcherSession.__new__(HindiDispatcherSession)
HindiDispatcherSession.__init__(_hi_all, _FakeWS())
_hi_all._accident_mode = True  # Phase 2: the accident sequence is gated on this
_hi_all.state.category = "Vehicle Collisions"
_hi_all.state.sub_type = "X"
_hi_all.state.description = "x"
_hi_all.state.location = {"lat": 1, "lng": 1, "label": "x"}
check("#1 Hindi fast path appends the canonical COMBINED question for an all-missing group",
      _hi_all._compose_single_round_reply("अच्छा...", {"update_form_field"})
      == "अच्छा... कुल कितनी गाड़ियाँ थीं, और क्या किसी को चोट लगी या कोई फँसा हुआ है?")

# #4: severity fast-track. A life-threatening condition skips the routine
# secondary safety/count questions and the summarize-and-confirm gate; the three
# essentials (type/location/description) still gate submission. Stays a
# notification record (no auto-dispatch implied).
check("#4 _is_critical: trapped", _sess_for("Vehicle Collisions", flags={"Trapped"})._is_critical())
check("#4 _is_critical: fire", _sess_for("Vehicle Collisions", flags={"Fire"})._is_critical())
check("#4 _is_critical: heavy bleeding", _sess_for("Vehicle Collisions", flags={"Heavy bleeding"})._is_critical())
check("#4 _is_critical: unconscious (Conscious discussed, not active)",
      _sess_for("Vehicle Collisions", flags_discussed={"Conscious"})._is_critical())
check("#4 _is_critical: not breathing (Breathing discussed, not active)",
      _sess_for("Vehicle Collisions", flags_discussed={"Breathing"})._is_critical())
# #1: an injury (casualties > 0) or a vulnerable victim now also fast-tracks,
# not only the explicit hazard flags.
check("#1 _is_critical: someone injured (casualties > 0)",
      _sess_for("Vehicle Collisions", casualties=1)._is_critical())
check("#1 _is_critical: multiple injured (casualties > 0)",
      _sess_for("Vehicle Collisions", casualties=4)._is_critical())
check("#1 _is_critical: vulnerable victim at risk (child/pregnant/elderly/disabled)",
      _sess_for("Vehicle Collisions", vulnerable_victim=True)._is_critical())
check("#4 not critical when only routine facts are known",
      not _sess_for("Vehicle Collisions", vehicles_involved=2, casualties=0)._is_critical())
check("#1 not critical when casualties is confirmed zero and nothing else",
      not _sess_for("Vehicle Collisions", casualties=0, vulnerable_victim=False)._is_critical())

_crit = _sess_for("Vehicle Collisions", flags={"Trapped"})
check("#4 critical + all essentials known -> no further questions (safety groups skipped)",
      _crit._compute_still_missing() == [])
check("#4 fast_track surfaced in the state block when critical",
      _crit._state_block()["fast_track"] is True)
_crit_no_desc = _sess_for("Vehicle Collisions", flags={"Fire"}, description="")
check("#4 critical still requires the 3 essentials before submit (description still asked)",
      _crit_no_desc._compute_still_missing() == ["a short description of what happened"])
_normal = _sess_for("Vehicle Collisions")
check("#4 non-critical still asks the routine combined safety question first, fast_track False",
      _normal._compute_still_missing()[0]
      == "how many vehicles were involved, and whether anyone is injured or trapped"
      and _normal._state_block()["fast_track"] is False)

# ── #4 Hindi staged / interim dispatch ────────────────────────────────────────
# Hindi (the REAL HindiDispatcherSession, not the base class used above) keeps
# collecting every field even when critical -- urgency is handled by an interim
# dispatch, not by cutting the report short. English is unchanged (asserted
# above via _sess_for, which builds a base DispatcherSession).
class _CapWS:
    def __init__(self): self.sent = []
    async def send_json(self, payload): self.sent.append(payload)

def _hi_staged(**state):
    s = HindiDispatcherSession.__new__(HindiDispatcherSession)
    HindiDispatcherSession.__init__(s, _CapWS())
    s._accident_mode = True  # Phase 2: these tests exercise the accident branch
    s.state.category = "Vehicle Collisions"
    s.state.sub_type = "X"
    s.state.description = "x"
    s.state.location = {"lat": 26.150, "lng": 91.780, "label": "NH-27"}
    for k, v in state.items():
        setattr(s.state, k, v)
    return s

_hi_crit = _hi_staged(flags={"Trapped"})
check("#4 Hindi critical does NOT short-circuit -- keeps collecting the secondary questions",
      _hi_crit._compute_still_missing() != [])
check("#4 Hindi critical still surfaces fast_track True (drives auto-submit-without-confirm)",
      _hi_crit._state_block()["fast_track"] is True)
check("#4 Hindi non-critical secondary-question ORDER matches the shared logic (no regression)",
      _hi_staged()._compute_still_missing()
      == _sess_for("Vehicle Collisions")._compute_still_missing())

# _pending_interim_services: ambulance when critical + location; fire on a fire/
# hazmat flag; nothing before a location is known; deduped once notified.
check("#4 interim: critical + location -> ambulance",
      _hi_staged(flags={"Trapped"})._pending_interim_services() == ["ambulance"])
check("#4 interim: fire flag -> ambulance + fire (fire is itself critical)",
      _hi_staged(flags={"Fire"})._pending_interim_services() == ["ambulance", "fire"])
check("#4 interim: hazmat flag also dispatches fire",
      "fire" in _hi_staged(flags={"Hazardous material"})._pending_interim_services())
_hi_noloc = _hi_staged(flags={"Trapped"}); _hi_noloc.state.location = None
check("#4 interim: NEVER dispatch before a location is known",
      _hi_noloc._pending_interim_services() == [])
check("#4 interim: a non-critical incident dispatches nothing early",
      _hi_staged(casualties=0)._pending_interim_services() == [])

async def _interim_dispatch_sends_frame_and_arms_line():
    s = _hi_staged(flags={"Trapped"})
    await s._maybe_interim_dispatch()
    frame = s.websocket.sent[-1]
    ok_frame = (
        frame["type"] == "interim_dispatch"
        and frame["services"] == ["ambulance"]
        and frame["location"]["label"] == "NH-27"
    )
    # The single deterministic reassurance line is armed EMPATHY-FIRST, then the
    # "help is being arranged" part -- honest wording only (no ETA/minutes), and
    # there is NO model note (the model never announces help itself).
    line = s._pending_interim_spoken or ""
    ok_line = (
        "दुख" in line and "एम्बुलेंस का इंतज़ाम" in line
        and line.index("दुख") < line.index("एम्बुलेंस")   # empathy BEFORE the ambulance line
        and "मिनट" not in line
        and not hasattr(s, "_pending_interim_note")       # note mechanism removed entirely
    )
    # deduped: a second pass with the same state sends nothing new
    before = len(s.websocket.sent)
    await s._maybe_interim_dispatch()
    ok_dedup = len(s.websocket.sent) == before
    return ok_frame and ok_line and ok_dedup and s._dispatched_services == {"ambulance"}

check("#4 interim: _maybe_interim_dispatch sends one frame + arms one empathy-first ETA-free line, and dedups",
      asyncio.run(_interim_dispatch_sends_frame_and_arms_line()))

async def _interim_turn_is_empathy_then_help_then_question():
    # #4: the interim turn is spoken DETERMINISTICALLY in the fixed order
    # empathy -> "help being arranged" -> next question, exactly once. The
    # model's own reply is IGNORED for speech this turn (used only for its tool
    # calls), so it can never reorder, double, or repeat the help announcement.
    s = _hi_staged(flags={"Trapped"})
    await s._maybe_interim_dispatch()
    spoken = []
    async def fake_reason(user_text, config=None):
        return "अच्छा... मैं एम्बुलेंस भेज रहा हूँ, क्या कोई फँसा है?"  # model tries to announce help
    async def fake_speak(text, allow_bargein=True, **_kw):
        spoken.append(text); return True
    async def _noop(*a, **k):
        return None
    s._reason = fake_reason
    s._speak_or_fallback = fake_speak
    s._preconnect_tts = _noop
    s._enter_listening = _noop
    s._opening_line_pending = False
    await s._agent_turn("कोई फँसा है")
    out = spoken[0] if spoken else ""
    canonical = "कुल कितनी गाड़ियाँ थीं, और क्या किसी को चोट लगी या कोई फँसा हुआ है?"
    return (
        len(spoken) == 1
        and out.startswith("ओह")                                   # empathy FIRST
        and out.index("दुख") < out.index("एम्बुलेंस का इंतज़ाम")   # empathy before help line
        and out.index("एम्बुलेंस का इंतज़ाम") < out.index(canonical)  # help before the question
        and out.endswith(canonical)                                # ends with the canonical question
        and "अच्छा" not in out                                     # the model's own reply is NOT spoken
        and s._pending_interim_spoken is None                      # consumed (spoken once)
    )

check("#4 interim: the turn is spoken empathy -> help-being-arranged -> question (model reply ignored, no repeat)",
      asyncio.run(_interim_turn_is_empathy_then_help_then_question()))

# Regression guard: the ENGLISH pipeline must be completely unaffected by #4 --
# base DispatcherSession has no staged-dispatch machinery at all.
check("#4 English (base DispatcherSession) has NO interim-dispatch method (Hindi-only change)",
      not hasattr(DispatcherSession, "_maybe_interim_dispatch")
      and hasattr(HindiDispatcherSession, "_maybe_interim_dispatch"))

async def _backstop_unconscious_triggers_fast_track():
    s = DispatcherSession.__new__(DispatcherSession)
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _FakeWS()
    s.state = DispatcherState(language="en-IN")
    s.state.caller_transcript = " There's been a crash, the driver is unconscious."
    await s._apply_local_signals_from_transcript()
    return s._is_critical() and "Conscious" in s.state.flags_discussed and "Conscious" not in s.state.flags
check("#4 backstop: 'the driver is unconscious' in the narrative triggers fast_track",
      asyncio.run(_backstop_unconscious_triggers_fast_track()))

async def _backstop_injury_triggers_fast_track():
    s = DispatcherSession.__new__(DispatcherSession)
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _FakeWS()
    s.state = DispatcherState(language="en-IN")
    s.state.caller_transcript = " Two cars crashed and two people are injured."
    await s._apply_local_signals_from_transcript()
    return (s.state.casualties or 0) > 0 and s._is_critical()
check("#1 backstop: a stated injury count in the narrative triggers fast_track",
      asyncio.run(_backstop_injury_triggers_fast_track()))

async def _backstop_vulnerable_victim_triggers_fast_track():
    s = DispatcherSession.__new__(DispatcherSession)
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _FakeWS()
    s.state = DispatcherState(language="en-IN")
    # A vulnerable person at risk, with no explicit casualty count or hazard flag.
    s.state.caller_transcript = " A small child was hit by a car near the market."
    await s._apply_local_signals_from_transcript()
    return s.state.vulnerable_victim and s._is_critical()
check("#1 backstop: a vulnerable victim (child) in the narrative triggers fast_track",
      asyncio.run(_backstop_vulnerable_victim_triggers_fast_track()))

def _fresh_hindi_session():
    s = HindiDispatcherSession.__new__(HindiDispatcherSession)
    HindiDispatcherSession.__init__(s, _FakeWS())
    s._accident_mode = True  # Phase 2: fast-path tests exercise the accident branch
    s.state.sub_type = "Car vs. Car Collision"
    s.state.category = "Vehicle Collisions"
    s.state.description = "Car collided with another car"
    s.state.vehicles_involved = 2
    s.state.location = {"lat": 26.140, "lng": 91.800, "label": "Guwahati"}
    return s

s = _fresh_hindi_session()
composed = s._compose_single_round_reply("अच्छा... दो लोग घायल हैं", {"update_form_field"})
check("fast path composes ack + canonical question with punctuation added",
      composed == "अच्छा... दो लोग घायल हैं। क्या किसी को चोट लगी है?")
check("fast path refuses when the ack contains its own question",
      s._compose_single_round_reply("ठीक है। क्या कोई फँसा है?", {"update_form_field"}) is None)
check("fast path refuses for tools whose results the model must read (submit/browse/location)",
      s._compose_single_round_reply("ठीक है।", {"update_form_field", "submit_incident"}) is None)
check("fast path refuses with no tool calls at all",
      s._compose_single_round_reply("ठीक है।", set()) is None)
s_done = _fresh_hindi_session()
s_done.state.casualties = 0
# Vehicle Collisions now groups fire+hazmat, so both must be discussed for the
# form to be complete (nothing missing).
s_done.state.flags_discussed = {"Trapped", "Fire", "Hazardous material"}
check("fast path refuses at the summarize-and-confirm stage (nothing missing)",
      s_done._compose_single_round_reply("ठीक है।", {"update_form_field"}) is None)

# The single biggest Exotel latency finding (2026-08): Sarvam returns tool calls
# with EMPTY content, so the fast path used to bail (not ack) and force a whole
# second reasoning round -> double latency + a verbose free-form reply + the
# round-1 timeout that fell back to Gemini. The fast path must now FIRE with an
# empty ack by substituting a short deterministic ack.
s_empty = _fresh_hindi_session()
composed_empty = s_empty._compose_single_round_reply("", {"update_form_field"})
check("fast path FIRES with an EMPTY ack (Novita returns tool calls with empty content)",
      composed_empty is not None and "?" in composed_empty
      and any(composed_empty.startswith(a) for a in _FAST_ACK_NEUTRAL))
s_crit = _fresh_hindi_session()
s_crit._ambulance_requested = True   # -> _is_critical() True -> warmer ack pool
composed_crit = s_crit._compose_single_round_reply("", {"update_form_field"})
check("fast path empty-ack uses the WARMER pool for a critical incident",
      composed_crit is not None and any(composed_crit.startswith(a) for a in _FAST_ACK_CRITICAL))
check("empty-ack fast path is DISABLED once submitted (guard unchanged)",
      s_crit.state.__setattr__("submitted", True) or
      s_crit._compose_single_round_reply("", {"update_form_field"}) is None)

class _FakeLLM:
    """Stand-in for llm_reasoning.llm_generate (Novita, OpenAI-compatible):
    returns canned NormalizedResults and counts calls, so the fast path's
    one-round-vs-two behavior is testable offline (no API call)."""
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0
    async def __call__(self, messages, tools, **kw):
        self.calls += 1
        return self._responses.pop(0)

def _llm_result(text, calls=()):
    from severity_engine.llm_reasoning import NormalizedResult, NormalizedToolCall
    return NormalizedResult(text, [NormalizedToolCall(f"call_{i}", n, a) for i, (n, a) in enumerate(calls)])

async def _with_fake_llm(fake, coro_fn):
    from severity_engine import dispatcher_hindi as dh
    orig = dh.llm_generate
    dh.llm_generate = fake
    try:
        return await coro_fn()
    finally:
        dh.llm_generate = orig

async def _reason_uses_single_round():
    s = _fresh_hindi_session()
    s.state.vehicles_involved = 2   # already known
    fake = _FakeLLM([_llm_result("अच्छा... किसी को चोट नहीं आई",
                                 [("update_form_field", {"field": "casualties", "number_value": 0})])])
    reply = await _with_fake_llm(fake, lambda: s._reason("किसी को चोट नहीं आई"))
    last = s._history[-1]
    # vehicles(2) + casualties(0) now known, so the count/injury/trapped group is
    # partial -> the individual trapped question (new shorter canonical).
    return (
        fake.calls == 1
        and reply == "अच्छा... किसी को चोट नहीं आई। क्या कोई फँसा हुआ है?"
        and s.state.casualties == 0
        and last.role == "model" and last.parts[0].text == reply
    )

async def _reason_injury_continues_collecting():
    # #4 (Hindi staged dispatch): an injury report (casualties > 0) makes the turn
    # critical but next_question stays present, so the single-round fast path
    # still fires (ONE round), appending the next canonical question.
    s = _fresh_hindi_session()
    fake = _FakeLLM([_llm_result("ओह... मैं समझ सकता हूँ",
                                 [("update_form_field", {"field": "casualties", "number_value": 2})])])
    reply = await _with_fake_llm(fake, lambda: s._reason("दो लोग घायल हैं"))
    return (
        fake.calls == 1
        and reply == "ओह... मैं समझ सकता हूँ। क्या कोई फँसा हुआ है?"
        and s.state.casualties == 2
        and s._is_critical()
    )

async def _reason_composes_with_empty_ack():
    # The model returns a tool call with EMPTY content: this composes in ONE
    # round (default ack + canonical question), never a second reasoning round.
    s = _fresh_hindi_session()
    fake = _FakeLLM([_llm_result("", [("update_form_field", {"field": "casualties", "number_value": 2})]),
                     _llm_result("SHOULD NOT BE USED")])
    reply = await _with_fake_llm(fake, lambda: s._reason("दो लोग घायल हैं"))
    return (fake.calls == 1 and s._turn_backend == "novita"
            and s.state.casualties == 2
            and any(reply.endswith(q) for q in _CANONICAL_QUESTIONS.values())
            and any(reply.startswith(a) for a in _FAST_ACK_NEUTRAL + _FAST_ACK_CRITICAL))

check("fast path answers in ONE Novita round and mirrors the reply into history",
      asyncio.run(_reason_uses_single_round()))
check("#4 Hindi injury report keeps collecting (fast path fires with the next question, not fast-track submit)",
      asyncio.run(_reason_injury_continues_collecting()))
check("empty round-0 ack composes in ONE round (a queued second response is never consumed), end-to-end",
      asyncio.run(_reason_composes_with_empty_ack()))

# Issue 3: BulbulStream splits a long utterance (the closing briefing) into
# sentence-level pieces so no single synthesis is long enough to drift off the
# configured voice; short replies stay one piece.
from severity_engine.sarvam_speech import _split_for_synthesis, _MAX_SYNTH_CHARS
check("Bulbul split: short text stays one piece",
      _split_for_synthesis("नमस्ते, क्या हुआ बताइए?") == ["नमस्ते, क्या हुआ बताइए?"])
check("Bulbul split: blank -> []", _split_for_synthesis("   ") == [])
_lg = " ".join(f"यह वाक्य संख्या {i} है।" for i in range(1, 40))
_pcs = _split_for_synthesis(_lg)
check("Bulbul split: a long utterance -> multiple pieces", len(_pcs) > 1)
check("Bulbul split: every piece within the char cap", all(len(p) <= _MAX_SYNTH_CHARS for p in _pcs))
check("Bulbul split: content preserved across pieces",
      "".join(_pcs).replace(" ", "") == _lg.replace(" ", ""))

async def _bulbul_speak_splits_long_utterance():
    from severity_engine import sarvam_speech as ss
    b = ss.BulbulStream.__new__(ss.BulbulStream)
    b._closed = False
    calls = []
    async def fake_speak_one(text):
        calls.append(text)
        yield b"\x00\x00"  # one dummy PCM frame per piece
    b._speak_one = fake_speak_one
    long_text = " ".join(f"वाक्य {i} यहाँ लिखा है।" for i in range(1, 40))
    out = [c async for c in b.speak(long_text)]
    # one _speak_one synthesis per piece, all yielded as one continuous stream
    return len(calls) > 1 and len(out) == len(calls)
check("Bulbul speak() synthesizes a long utterance as several config'd pieces (#3)",
      asyncio.run(_bulbul_speak_splits_long_utterance()))

# Real reported bug: the Hindi agent spoke internal tool-result fields aloud
# ("tone reminder", ...). _strip_meta_leak (run in _render_for_speech) removes
# leaked tokens + parenthesized system notes; natural Hindi speech is untouched.
from severity_engine.dispatcher_hindi import _strip_meta_leak, _HINDI_OPENING_LINE
check("meta strip: leaves clean Hindi untouched",
      _strip_meta_leak("ओह... मुझे यह सुनकर दुख हुआ। क्या कोई फँसा हुआ है?")
      == "ओह... मुझे यह सुनकर दुख हुआ। क्या कोई फँसा हुआ है?")
check("meta strip: removes a snake_case token word",
      "tone_reminder" not in _strip_meta_leak("ठीक है। tone_reminder क्या हुआ बताइए?"))
check("meta strip: removes 'tone reminder' (spaced) and 'next question'",
      _strip_meta_leak("tone reminder और next question मत बोलो।").find("reminder") == -1)
check("meta strip: drops a parenthesized system note entirely",
      "SYSTEM UPDATE" not in _strip_meta_leak("(SYSTEM UPDATE — internal) मैं मदद भेज रहा हूँ।")
      and "मदद" in _strip_meta_leak("(SYSTEM UPDATE — internal) मैं मदद भेज रहा हूँ।"))
check("meta strip: strips a leaked label:value clause but keeps the real reply",
      "fast_track" not in _strip_meta_leak("(fast_track: true) घबराइए मत... मदद आ रही है।")
      and "घबराइए मत" in _strip_meta_leak("(fast_track: true) घबराइए मत... मदद आ रही है।"))

def _render_strips_meta_leak():
    from severity_engine import dispatcher_hindi as dh
    s = dh.HindiDispatcherSession.__new__(dh.HindiDispatcherSession)
    s._last_opener = None
    out = s._render_for_speech("ठीक है। (tone_reminder: caller injured) क्या हुआ बताइए?")
    return "tone_reminder" not in out and "क्या हुआ" in out
check("_render_for_speech strips leaked meta before Bulbul",
      _render_strips_meta_leak())

def _compose_strips_meta_from_ack():
    # A leaked-meta ack composes cleanly (fast path preserved), meta removed.
    s = _fresh_hindi_session()
    composed = s._compose_single_round_reply(
        "अच्छा... दो लोग घायल हैं (tone_reminder: be gentle)", {"update_form_field"})
    return composed is not None and "tone_reminder" not in composed
check("_compose_single_round_reply strips leaked meta from the ack",
      _compose_strips_meta_from_ack())

# Issue 2: an explicit ambulance request from the caller makes the Hindi
# fast-track fire (critical), so the model stops asking routine secondary
# questions and submits once the essentials are in. Hindi-scoped -- the shared
# English _is_critical is untouched.
from severity_engine.dispatcher_hindi import _AMBULANCE_REQUEST_RE
check("ambulance regex matches Devanagari + Latin spellings, not unrelated text",
      all(_AMBULANCE_REQUEST_RE.search(t) for t in
          ["एम्बुलेंस भेजो", "एंबुलेंस जल्दी चाहिए", "please send an ambulance asap"])
      and not _AMBULANCE_REQUEST_RE.search("दो गाड़ियाँ आपस में टकराईं"))

async def _hindi_ambulance_request_is_critical():
    from severity_engine import dispatcher_hindi as dh
    s = dh.HindiDispatcherSession.__new__(dh.HindiDispatcherSession)
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _FakeWS()
    s.state = DispatcherState(language="hi-IN")
    s._ambulance_requested = False
    s._accident_mode = False   # Phase 2: bare ambulance latch still drives _is_critical
    before = s._is_critical()                     # no ambulance, no injury -> not critical
    s.state.caller_transcript = " एक्सीडेंट हुआ है, जल्दी एम्बुलेंस भेजो!"
    await s._apply_local_signals_from_transcript()
    return (
        before is False
        and s._ambulance_requested is True
        and s._is_critical() is True
        and s._state_block()["fast_track"] is True
    )
check("#2 an ambulance request makes the Hindi fast-track fire (critical)",
      asyncio.run(_hindi_ambulance_request_is_critical()))

def _english_is_critical_unaffected_by_ambulance():
    # The SHARED English _is_critical has no ambulance override -> a fresh
    # (non-injury) English session is not critical, i.e. Hindi's change didn't
    # leak into dispatcher_live.
    from severity_engine.dispatcher_live import DispatcherSession
    s = DispatcherSession.__new__(DispatcherSession)
    s.state = DispatcherState(language="en-IN")
    return s._is_critical() is False and not hasattr(s, "_ambulance_requested")
check("English _is_critical is unaffected by the Hindi ambulance override",
      _english_is_critical_unaffected_by_ambulance())

# Real reported bug: the Hindi model skipped the fixed 1033 welcome greeting and
# opened straight with the location question. The greeting is now spoken
# deterministically as a prefix on the FIRST agent turn only (never left to the
# model, never repeated on later turns).
def _fresh_opening_session():
    from severity_engine import dispatcher_hindi as dh
    s = dh.HindiDispatcherSession.__new__(dh.HindiDispatcherSession)
    s._ws_send_lock = asyncio.Lock()
    s.websocket = _FakeWS()
    s.state = DispatcherState(language="hi-IN")
    s._opening_line_pending = True
    s._ended = asyncio.Event()
    s._last_opener = None
    s._turn_stats = {}
    s._turn_backend = None             # reasoning backend: mirrors __init__ (helper skips it)
    s._quota_hits = 0
    s._turn_index = 0
    s._call_turns = []
    s._fp_skip = None
    s._pending_interim_spoken = None   # #4: mirrors __init__ (helper skips it)
    return s

async def _hindi_opening_turn_greeting_one_utterance():
    # Issue 1 (fixed): the 1033 greeting + the model's opening reply are spoken
    # as ONE UNINTERRUPTIBLE utterance in _agent_turn -- so no between-turn
    # "interrupted"/flush can drop the greeting (the failure a separate greeting
    # utterance had). Later turns speak only the model reply.
    from severity_engine import dispatcher_hindi as dh
    s = _fresh_opening_session()
    spoken = []
    async def fake_reason(user_text, config=None):
        return "क्या यह लोकेशन सही है? क्या हुआ, बताइए?"
    async def fake_speak(text, allow_bargein=True, **_kw):
        spoken.append((text, allow_bargein)); return True
    async def fake_noop(*a, **k):
        return None
    s._reason = fake_reason
    s._speak_or_fallback = fake_speak
    s._preconnect_tts = fake_noop
    s._enter_listening = fake_noop

    await s._agent_turn("(opening)")
    first_ok = (
        len(spoken) == 1
        and spoken[0][0].startswith(dh._HINDI_OPENING_LINE)  # greeting first, same utterance
        and "क्या हुआ" in spoken[0][0]                         # ...then the model's question
        and spoken[0][1] is False                            # uninterruptible
        and s._opening_line_pending is False
    )
    spoken.clear()
    await s._agent_turn("दो गाड़ियाँ टकराईं")             # a later turn
    later_ok = len(spoken) == 1 and not spoken[0][0].startswith(dh._HINDI_OPENING_LINE)
    return first_ok and later_ok
check("Hindi 1033 greeting + first reply are ONE uninterruptible utterance; later turns don't repeat it",
      asyncio.run(_hindi_opening_turn_greeting_one_utterance()))

async def _hindi_greeting_still_spoken_when_model_silent():
    # Even if the model returns nothing on the opening turn, the greeting (+ a
    # fallback question) is still spoken.
    from severity_engine import dispatcher_hindi as dh
    s = _fresh_opening_session()
    spoken = []
    async def fake_reason(user_text, config=None):
        return ""                       # model produced nothing usable
    async def fake_speak(text, allow_bargein=True, **_kw):
        spoken.append(text); return True
    async def fake_noop(*a, **k):
        return None
    s._reason = fake_reason
    s._speak_or_fallback = fake_speak
    s._preconnect_tts = fake_noop
    s._enter_listening = fake_noop
    await s._agent_turn("(opening)")
    return (
        len(spoken) == 1
        and spoken[0].startswith(dh._HINDI_OPENING_LINE)
        and dh._OPENING_FALLBACK_QUESTION in spoken[0]
    )
check("Hindi 1033 greeting is spoken even if the model returns nothing (fallback question)",
      asyncio.run(_hindi_greeting_still_spoken_when_model_silent()))

# WebSocket keepalive (real reported bug, persisting even after the 3-segment
# split: the call would sometimes go silent mid-briefing with no error shown
# at all -- not a spoken cutoff, a hard connection drop). Root cause: this
# WebSocket had no application-level keepalive, and the post-submission phase
# has genuinely idle stretches (waiting on dispatch_update, and between
# briefing segments while Gemini generates the next one) that a proxy's idle-
# connection timeout could close out from under the call -- which the
# frontend then treats as a normal, silent call end once submitted=True (see
# submittedRef in useVoiceDispatcher.ts). Fixed with a periodic lightweight
# frame sent for the whole call. Shared by both dispatchers (Hindi's own
# dispatch_update wait has the identical risk, even though only English was
# reported so far).
import logging as _logging2

class _KeepaliveWS:
    def __init__(self):
        self.sent = []
    async def send_json(self, payload):
        self.sent.append(payload)

async def _keepalive_fires_periodically_and_cancels_cleanly():
    from severity_engine import dispatcher_live as dl
    old = dl._KEEPALIVE_INTERVAL_S
    dl._KEEPALIVE_INTERVAL_S = 0.2
    _logging2.disable(_logging2.CRITICAL)
    try:
        s = DispatcherSession.__new__(DispatcherSession)
        s._ws_send_lock = asyncio.Lock()
        s.websocket = _KeepaliveWS()
        task = asyncio.create_task(s._keepalive())
        await asyncio.sleep(0.65)  # should fire at least twice
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        keepalives = [m for m in s.websocket.sent if m.get("type") == "keepalive"]
        return len(keepalives) >= 2
    finally:
        dl._KEEPALIVE_INTERVAL_S = old
        _logging2.disable(_logging2.NOTSET)

check("keepalive task sends periodic frames and cancels cleanly (no hang, no exception)",
      asyncio.run(_keepalive_fires_periodically_and_cancels_cleanly()))

# ── Multi-intent helpline: curated knowledge base (Phase 1) ───────────────────
# The scheme/legal/what-to-do answers must come from this curated, sourced KB --
# never LLM invention. These tests lock the verified figures + structure so a
# future edit can't silently drop a source, a note, or a key fact.
from severity_engine.knowledge_base import (
    KNOWLEDGE_BASE, INFO_TOPICS, lookup_info, describe_topics,
)

_EXPECTED_TOPICS = {
    "golden_hour_cashless", "rah_veer_good_samaritan", "hit_and_run_compensation",
    "ayushman_bharat", "insurance_claim", "move_vehicle", "night_safety",
}
check("KB has the expected helpline topics",
      set(INFO_TOPICS) == _EXPECTED_TOPICS and set(KNOWLEDGE_BASE) == _EXPECTED_TOPICS)

# Every entry is well-formed: non-empty Hindi + English answer + a source.
_kb_ok = all(
    e.get("hi", "").strip() and e.get("en", "").strip() and e.get("source", "").strip()
    and isinstance(e.get("labels"), list) and e["labels"]
    for e in KNOWLEDGE_BASE.values()
)
check("every KB entry has non-empty hi/en text, labels, and a source", _kb_ok)

# Scheme entries carry the conservative "confirm current details" disclaimer.
for _k in ("golden_hour_cashless", "rah_veer_good_samaritan", "hit_and_run_compensation",
           "ayushman_bharat", "insurance_claim"):
    _e = KNOWLEDGE_BASE[_k]
    check(f"KB scheme entry {_k!r} carries a hi + en disclaimer note",
          bool(_e.get("note_hi", "").strip()) and bool(_e.get("note_en", "").strip()))

# Verified figures are present verbatim (guards against silent corruption).
check("KB golden-hour/PM-RAHAT states ₹1.5 lakh + 7 days + §162",
      "डेढ़ लाख" in KNOWLEDGE_BASE["golden_hour_cashless"]["hi"]
      and "1.5 lakh" in KNOWLEDGE_BASE["golden_hour_cashless"]["en"]
      and "सात दिन" in KNOWLEDGE_BASE["golden_hour_cashless"]["hi"]
      and "162" in KNOWLEDGE_BASE["golden_hour_cashless"]["en"])
check("KB Rah-Veer/Good-Samaritan states ₹25,000 + §134A",
      "पच्चीस हज़ार" in KNOWLEDGE_BASE["rah_veer_good_samaritan"]["hi"]
      and "25,000" in KNOWLEDGE_BASE["rah_veer_good_samaritan"]["en"]
      and "134A" in KNOWLEDGE_BASE["rah_veer_good_samaritan"]["en"])
check("KB hit-and-run states ₹2 lakh death / ₹50,000 grievous injury",
      "दो लाख" in KNOWLEDGE_BASE["hit_and_run_compensation"]["hi"]
      and "पचास हज़ार" in KNOWLEDGE_BASE["hit_and_run_compensation"]["hi"]
      and "2,00,000" in KNOWLEDGE_BASE["hit_and_run_compensation"]["en"]
      and "50,000" in KNOWLEDGE_BASE["hit_and_run_compensation"]["en"])
check("KB Ayushman states ₹5 lakh + 70+ Vay Vandana",
      "पाँच लाख" in KNOWLEDGE_BASE["ayushman_bharat"]["hi"]
      and "5 lakh" in KNOWLEDGE_BASE["ayushman_bharat"]["en"]
      and "वय वंदना" in KNOWLEDGE_BASE["ayushman_bharat"]["hi"])

# lookup_info + describe_topics behave.
check("lookup_info returns an entry for a valid topic and None for an unknown one",
      lookup_info("golden_hour_cashless") is KNOWLEDGE_BASE["golden_hour_cashless"]
      and lookup_info("does_not_exist") is None and lookup_info("") is None)
check("describe_topics lists every topic key for the prompt",
      all(k in describe_topics() for k in _EXPECTED_TOPICS))

# ── Multi-intent helpline: backend routing + accident gating (Phase 2) ────────
# The accident-collection flow is now ONE branch, entered only on an accident/
# injury. General calls (facility/info/complaint/breakdown) must never be forced
# into the incident form, and English must be byte-identical.
from severity_engine.helpline_tools import HELPLINE_TOOL_DECLARATIONS, HelplineToolsMixin
from severity_engine.dispatcher_live import _TOOL_DECLARATIONS

def _hi_general():
    s = HindiDispatcherSession.__new__(HindiDispatcherSession)
    HindiDispatcherSession.__init__(s, _CapWS())
    return s

# Combined tool set: Hindi has the accident tools PLUS the 3 helpline tools;
# English's shared _TOOL_DECLARATIONS is NOT mutated.
_hi_tool_names = {d["name"] for d in _TOOL_DECLARATIONS} | {d["name"] for d in HELPLINE_TOOL_DECLARATIONS}
check("#P2 Hindi tool set adds find_nearest_facility / answer_info_question / lodge_complaint",
      {"find_nearest_facility", "answer_info_question", "lodge_complaint"} <= _hi_tool_names)
check("#P2 the shared accident-tool declarations were NOT mutated (English-safe)",
      all(d["name"] not in {"find_nearest_facility", "answer_info_question", "lodge_complaint"}
          for d in _TOOL_DECLARATIONS)
      and HelplineToolsMixin not in DispatcherSession.__mro__)

check("#P2 general helpline mode imposes no accident next_question",
      _hi_general()._accident_mode is False and _hi_general()._compute_still_missing() == [])

async def _p2_interim_suppressed_in_general():
    s = _hi_general(); s.state.location = {"lat": 26.150, "lng": 91.780, "label": "Guwahati"}
    s._ambulance_requested = True  # 'ambulance ka number' style -- must NOT dispatch
    before = len(s.websocket.sent)
    await s._maybe_interim_dispatch()
    return len(s.websocket.sent) == before
check("#P2 interim dispatch is suppressed in general mode (facility mention != emergency)",
      asyncio.run(_p2_interim_suppressed_in_general()))

async def _p2_accident_tool_enters_accident_mode():
    s = _hi_general()
    await s._dispatch_tool("search_incident_categories", {})
    return s._accident_mode is True
check("#P2 calling an accident tool enters accident mode",
      asyncio.run(_p2_accident_tool_enters_accident_mode()))

async def _p2_backstop_injury_enters_accident_mode():
    inj = _hi_general(); inj.state.caller_transcript = " मेरी पत्नी घायल है, बहुत खून बह रहा है "
    await inj._apply_local_signals_from_transcript()
    gen = _hi_general(); gen.state.caller_transcript = " पास में कौन सा पेट्रोल पंप है "
    await gen._apply_local_signals_from_transcript()
    return inj._accident_mode is True and gen._accident_mode is False
check("#P2 backstop: an injury transcript enters accident mode; a facility query stays general",
      asyncio.run(_p2_backstop_injury_enters_accident_mode()))

async def _p2_answer_info_question():
    s = _hi_general()
    good = await s._dispatch_tool("answer_info_question", {"topic": "golden_hour_cashless"})
    miss = await s._dispatch_tool("answer_info_question", {"topic": "unknown_topic"})
    return (good["ok"] and good["found"] and "डेढ़ लाख" in good["answer_hi"]
            and miss["found"] is False and "known_topics" in miss
            and s._accident_mode is False)   # an info query never enters accident mode
check("#P2 answer_info_question returns KB facts, honest miss, and never enters accident mode",
      asyncio.run(_p2_answer_info_question()))

async def _p2_find_nearest_facility_roundtrip():
    s = _hi_general(); s.state.location = {"lat": 26.150, "lng": 91.780, "label": "Guwahati"}
    task = asyncio.create_task(s._dispatch_tool("find_nearest_facility", {"facility_type": "hospital"}))
    await asyncio.sleep(0.02)
    frame = s.websocket.sent[-1]
    ok_req = frame["type"] == "request_facility" and frame["facilityType"] == "hospital"
    s._resolve_helpline_client_message("facility_result", {"requestId": frame["requestId"],
        "facility": {"name": "GMCH", "contactNumber": "011-1", "distanceKm": 3.2, "etaMinutes": 9}})
    res = await task
    # no-location path returns needs_location and sends no frame
    s2 = _hi_general()
    noloc = await s2._dispatch_tool("find_nearest_facility", {"facility_type": "mechanic"})
    return (ok_req and res["ok"] and res["facility"]["name"] == "GMCH"
            and noloc.get("needs_location") is True and s._accident_mode is False)
check("#P2 find_nearest_facility does the request/resolve round-trip (needs_location without GPS)",
      asyncio.run(_p2_find_nearest_facility_roundtrip()))

async def _p2_lodge_complaint_roundtrip():
    s = _hi_general(); s.state.location = {"lat": 26.150, "lng": 91.780, "label": "NH-27"}
    task = asyncio.create_task(s._dispatch_tool("lodge_complaint",
        {"description": "large pothole", "complaint_type": "pothole"}))
    await asyncio.sleep(0.02)
    frame = s.websocket.sent[-1]
    ok_req = frame["type"] == "request_complaint" and frame["complaintType"] == "pothole"
    s._resolve_helpline_client_message("complaint_result",
        {"requestId": frame["requestId"], "referenceId": "RPOT-ABCD"})
    res = await task
    return ok_req and res["ok"] and res["reference_id"] == "RPOT-ABCD" and s._accident_mode is False
check("#P2 lodge_complaint does the request/resolve round-trip and returns a real reference id",
      asyncio.run(_p2_lodge_complaint_roundtrip()))

# English pipeline must be completely untouched by the multi-intent work.
check("#P2 English (base DispatcherSession) has NO helpline tools and NO accident_mode",
      not hasattr(DispatcherSession, "_tool_find_nearest_facility")
      and not hasattr(DispatcherSession, "_tool_answer_info_question")
      and not hasattr(DispatcherSession, "_dispatch_helpline_tool" if False else "_maybe_dispatch_helpline_tool"))
_en_probe = DispatcherSession.__new__(DispatcherSession)
_en_probe.state = DispatcherState(language="en-IN")
_en_probe.state.category = "Vehicle Collisions"; _en_probe.state.sub_type = "X"
_en_probe.state.description = "x"; _en_probe.state.location = {"lat": 1, "lng": 1, "label": "x"}
_en_probe.state.flags = {"Trapped"}
check("#P2 English fast-track short-circuit is unchanged (critical -> no further questions)",
      _en_probe._compute_still_missing() == [] and not hasattr(_en_probe, "_accident_mode"))

# call_intent classification for Post-Call Analytics: a general helpline call is
# emitted as "information" (so it's logged with outcome "information" and kept out
# of the accident completion rate); an accident call as "accident"; accident
# outranks information and is emitted once per level.
async def _p2_call_intent_classification():
    def intents(sent):
        return [f["intent"] for f in sent if f.get("type") == "call_intent"]

    async def fac(facility_type="", capability=""):
        return {"ok": True, "facility": {"name": "H"}, "needs_location": False}

    async def comp(description="", complaint_type="road_defect"):
        return {"ok": True, "reference_id": "HD-1"}

    info = _hi_general(); info.state.location = {"lat": 26.150, "lng": 91.780, "label": "D"}
    info._tool_find_nearest_facility = fac; info._tool_lodge_complaint = comp
    await info._dispatch_tool("find_nearest_facility", {"facility_type": "hospital"})
    await info._dispatch_tool("answer_info_question", {"topic": "golden_hour_cashless"})

    acc = _hi_general()
    await acc._dispatch_tool("search_incident_categories", {})

    upg = _hi_general(); upg.state.location = {"lat": 26.150, "lng": 91.780, "label": "D"}
    upg._tool_find_nearest_facility = fac
    await upg._dispatch_tool("find_nearest_facility", {"facility_type": "tow"})
    await upg._dispatch_tool("search_incident_type", {"description": "crash"})

    return (intents(info.websocket.sent) == ["information"]
            and intents(acc.websocket.sent) == ["accident"]
            and intents(upg.websocket.sent) == ["information", "accident"])
check("#P2 call_intent: general -> 'information' (once), accident -> 'accident', info upgrades to accident",
      asyncio.run(_p2_call_intent_classification()))

# ── Exotel telephony integration (transport adapter only) ─────────────────────
# The adapter translates Exotel AgentStream <-> the browser protocol and runs the
# SAME HindiDispatcherSession; ExotelHindiSession overrides ONLY location
# acquisition (a composed GeocodeLocationProvider: geocode-from-speech + retry, no
# default). Data/ETA/complaint reuse the app's real endpoints via services.py. The
# browser pipeline must stay unchanged.
import base64 as _b64
import json as _json
import integrations.exotel.services as _EXSV
from integrations.exotel.session import (
    ExotelWebSocketAdapter, ExotelHindiSession, ExotelEnglishSession, make_exotel_session,
)
from integrations.exotel.location import GeocodeLocationProvider

class _FakeExotelWS:
    def __init__(self, inbound): self._in = list(inbound); self.sent = []
    async def receive(self):
        if self._in: return self._in.pop(0)
        await asyncio.sleep(0.005); return {"type": "websocket.disconnect"}
    async def send_json(self, f): self.sent.append(f)
    async def close(self): pass

def _ex_msg(d): return {"type": "websocket.receive", "text": _json.dumps(d)}

async def _exotel_adapter_translates():
    pcm = b"\x11\x00" * 160
    ex = _FakeExotelWS([
        _ex_msg({"event": "start", "stream_sid": "SS", "start": {"call_sid": "C1", "from": "+9199", "media_format": {"sample_rate": 16000}}}),
        _ex_msg({"event": "media", "media": {"payload": _b64.b64encode(pcm).decode()}}),
        _ex_msg({"event": "stop"}),
    ])
    ad = ExotelWebSocketAdapter(ex, exotel_rate=16000); ad.start()
    m1 = await ad.receive(); m2 = await ad.receive()
    await ad.send_bytes(b"\x22\x00" * 240)
    await ad.send_json({"type": "interrupted"})
    await ad.send_json({"type": "transcript", "role": "user", "text": "बागपत"})
    return (m1.get("bytes") == pcm and m2["type"] == "websocket.disconnect"
            and ad.call_sid == "C1" and ad.from_number == "+9199"
            and ex.sent[-2]["event"] == "media" and ex.sent[-1]["event"] == "clear"
            and ad.last_caller_utterance == "बागपत")
check("#EX adapter translates media->16k / stop->disconnect / Bulbul->media / interrupted->clear / transcript",
      asyncio.run(_exotel_adapter_translates()))

# ── IVR locale routing (Phase 2): ?locale= -> the right pipeline, single source ──
def _mk_ad(locale="hi-IN", gate=False):
    return ExotelWebSocketAdapter(_FakeExotelWS([]), 8000, gate_caller_audio=gate, locale=locale)
_route_en = make_exotel_session("en-IN", _mk_ad("en-IN", True))
_route_hi = make_exotel_session("hi-IN", _mk_ad())
_route_missing = make_exotel_session("", _mk_ad())       # missing -> Hindi (default) + warn
_route_unknown = make_exotel_session("fr-FR", _mk_ad())  # unrecognized -> Hindi (default) + warn
check("#EX locale routing: en-IN->English, hi-IN/missing/unknown->Hindi (phone defaults to Hindi)",
      type(_route_en) is ExotelEnglishSession and type(_route_hi) is ExotelHindiSession
      and type(_route_missing) is ExotelHindiSession and type(_route_unknown) is ExotelHindiSession)

async def _exotel_locale_from_custom_params():
    # Exotel carries the IVR's DTMF locale in the `start` event's custom_parameters
    # when it's NOT in the URL query string -> the router reads it there. Since
    # the 2026-12 migration English keeps barge-in (shared Hindi pipeline), so
    # configure_for_locale leaves the echo gate OFF for en-IN too.
    ex = _FakeExotelWS([
        _ex_msg({"event": "start", "stream_sid": "SS", "start": {"call_sid": "C", "from": "+91",
                 "media_format": {"sample_rate": 8000}, "custom_parameters": {"locale": "en-IN"}}}),
        _ex_msg({"event": "stop"}),
    ])
    ad = ExotelWebSocketAdapter(ex, exotel_rate=8000)
    ad.start()
    await ad.wait_for_start(2.0)
    locale = str(ad.custom_parameters.get("locale") or "").strip()
    ad.configure_for_locale(locale)
    sess = make_exotel_session(locale, ad)
    return (locale == "en-IN" and ad._gate_caller_audio is False
            and ad.query_params["locale"] == "en-IN" and isinstance(sess, ExotelEnglishSession))
check("#EX locale from start custom_parameters (fallback when not in the URL) -> English session (barge-in kept)",
      asyncio.run(_exotel_locale_from_custom_params()))

# ── Echo guard (Phase 3): English drops caller audio while the agent speaks ──
# (replaces the browser mic-gate that a phone line doesn't have; Hindi keeps barge-in)
async def _echo_gate_media(gate, speaking, locale="en-IN"):
    pcm = b"\x11\x00" * 160
    ex = _FakeExotelWS([
        _ex_msg({"event": "start", "stream_sid": "SS", "start": {"call_sid": "C", "from": "+91", "media_format": {"sample_rate": 8000}}}),
        _ex_msg({"event": "media", "media": {"payload": _b64.b64encode(pcm).decode()}}),
        _ex_msg({"event": "stop"}),
    ])
    ad = ExotelWebSocketAdapter(ex, exotel_rate=8000, gate_caller_audio=gate, locale=locale)
    ad._agent_speaking = speaking  # set before the read loop processes the media frame
    ad.start()
    return await ad.receive()  # first inbound: the caller bytes if forwarded, else the disconnect
async def _echo_gate_tests():
    dropped = await _echo_gate_media(gate=True, speaking=True)              # English + speaking -> drop
    forwarded = await _echo_gate_media(gate=True, speaking=False)          # English + listening -> forward
    hindi = await _echo_gate_media(gate=False, speaking=True, locale="hi-IN")  # Hindi -> never gates
    # status + playback-tail tracking drive _agent_is_speaking:
    ad = ExotelWebSocketAdapter(_FakeExotelWS([]), 8000, gate_caller_audio=True, locale="en-IN")
    await ad.send_json({"type": "status", "state": "speaking"});  spk = ad._agent_is_speaking()
    await ad.send_json({"type": "status", "state": "listening"}); lst = ad._agent_is_speaking()
    await ad.send_bytes(b"\x00\x00" * 24000)                      # ~1s of 24k audio -> tail keeps gate on
    tail = ad._agent_is_speaking()
    return (dropped["type"] == "websocket.disconnect" and forwarded.get("bytes") is not None
            and hindi.get("bytes") is not None and spk is True and lst is False and tail is True)
check("#EX echo gate mechanism (opt-in): drops caller media while speaking (status+playback tail), forwards while listening",
      asyncio.run(_echo_gate_tests()))
def _locale_gate_config():
    ad = ExotelWebSocketAdapter(_FakeExotelWS([]), 8000)
    ad.configure_for_locale("en-IN"); en = ad._gate_caller_audio
    ad.configure_for_locale("hi-IN"); hi = ad._gate_caller_audio
    return en is False and hi is False and ad.query_params == {"locale": "hi-IN"}
check("#EX English now keeps barge-in like Hindi (echo gate off for every locale; Gemini Live NO_INTERRUPTION removed)",
      _locale_gate_config())

def _english_phone_prompt_rewrite():
    sess = ExotelEnglishSession(_mk_ad("en-IN", True), "en-IN")
    text = sess._gen_config.system_instruction
    return ("PHONE-CALL LOCATION RULE" in text
            and "map-pin button" not in text
            and "PHONE-CALL LOCATION RULE" in sess._briefing_config.system_instruction
            and sess.state.language == "en-IN"
            and sess._llm_task == "voice_en"
            and sess._X_FACILITY_FILLERS["hospital"].startswith("One moment")
            and sess._L_OPENING_LINE.startswith("Welcome"))
check("#EX English phone session (shared pipeline) rewrites the phone location prompt and uses English fillers/lines",
      _english_phone_prompt_rewrite())

def _ex_session():
    return ExotelHindiSession(ExotelWebSocketAdapter(_FakeExotelWS([]), 16000))

async def _exotel_location_geocode_retry():
    _orig_geo = _EXSV.geocode_landmark  # restore after — the provider late-binds to this
    async def _ok(_t): return {"lat": 26.150, "lng": 91.780, "label": "Ganeshguri"}
    async def _fail(_t): return None
    try:
        _EXSV.geocode_landmark = _ok
        s = _ex_session(); s.websocket.last_caller_utterance = "NH-27 Ganeshguri"
        ok = (await s._tool_get_current_location())["status"] == "ok" and s.state.location["label"] == "Ganeshguri"
        _EXSV.geocode_landmark = _fail
        s = _ex_session(); s.websocket.last_caller_utterance = "कुछ पता नहीं"
        r1 = await s._tool_get_current_location(); r2 = await s._tool_get_current_location(); r3 = await s._tool_get_current_location()
        retry_then_terminate = ("next_step" in r1 and s.state.location is None and "call back" in r3["next_step"])
        up = _ex_session()  # upfront: no caller speech -> silent unavailable, no prompt
        silent = ("next_step" not in (await up._tool_get_current_location()))
        fac = _ex_session(); fac.websocket.last_caller_utterance = "मुझे हॉस्पिटल चाहिए"
        facneeds = (await fac._tool_find_nearest_facility(facility_type="hospital"))["needs_location"] is True
        return ok and retry_then_terminate and silent and facneeds
    finally:
        _EXSV.geocode_landmark = _orig_geo
check("#EX location: geocode success sets it; failure asks for a landmark, then terminates; upfront stays silent; no default",
      asyncio.run(_exotel_location_geocode_retry()))

# Composition: GeocodeLocationProvider is a standalone, injectable unit (the
# geocode/retry/terminate policy lives here once, not duplicated in the session).
async def _exotel_location_provider_composition():
    async def _ok(_t): return {"lat": 26.150, "lng": 91.780, "label": "Ganeshguri"}
    async def _fail(_t): return None
    p_ok = GeocodeLocationProvider(lambda: "NH-27", geocode=_ok)
    o1 = await p_ok.acquire()
    p_silent = GeocodeLocationProvider(lambda: "", geocode=_ok)
    o2 = await p_silent.acquire()
    p_fail = GeocodeLocationProvider(lambda: "somewhere", geocode=_fail, max_attempts=3)
    a = await p_fail.acquire(); b = await p_fail.acquire(); c = await p_fail.acquire()
    return (o1.ok and o1.location["label"] == "Ganeshguri"
            and o2.silent and not o2.ok and o2.next_step is None
            and a.next_step and not a.terminate and not b.terminate and c.terminate)
check("#EX GeocodeLocationProvider (composition): success / silent-when-empty / ask x2 then terminate — injectable, no default",
      asyncio.run(_exotel_location_provider_composition()))

# Location BACKSTOP (2026-08): the model doesn't reliably re-call
# get_current_location after the caller names a place (live bug: stuck asking for
# location for 5 turns after "Ganeshguri near Big Bazaar"). try_opportunistic resolves
# it from the caller's own words, but ONLY for a place-looking utterance and ONLY a
# verified hit -- an accident description must never set a bogus location.
from integrations.exotel.location import looks_like_location, label_verifies
check("#EX looks_like_location: place text (Latin token / Devanagari cue) True; accident description False",
      looks_like_location("ganeshguri near big bazaar") and looks_like_location("गणेशगुड़ी के पास")
      and looks_like_location("गणेशगुड़ी रोड") and not looks_like_location("दो कारें आपस में टकराई हैं")
      and not looks_like_location("तीन लोग घायल हैं") and not looks_like_location("हाँ ठीक है"))
check("#EX label_verifies: Latin query needs a token in the label; mismatch rejected; Devanagari-only trusted",
      label_verifies("ganeshguri big bazaar", "GS Road, Ganeshguri, Guwahati")
      and not label_verifies("ambulance please", "Nemcare Hospital, Bhangagarh")
      and label_verifies("गणेशगुड़ी के पास", "Ganeshguri, Guwahati"))

async def _exotel_backstop_opportunistic():
    async def _geo(text):  # a place resolves; a non-place returns Google's bogus business
        if "ganeshguri" in text.lower() or "गणेशगुड़ी" in text:
            return {"lat": 26.155, "lng": 91.782, "label": "Ganeshguri, Guwahati"}
        return {"lat": 26.190, "lng": 91.670, "label": "Some Random Shop, Amingaon"}  # bogus
    resolved = GeocodeLocationProvider(lambda: "गणेशगुड़ी के पास", geocode=_geo)
    accident = GeocodeLocationProvider(lambda: "दो कारें आपस में टकराई हैं", geocode=_geo)
    latin_nonplace = GeocodeLocationProvider(lambda: "ambulance please", geocode=_geo)
    r1 = await resolved.try_opportunistic()
    r2 = await accident.try_opportunistic()      # not place-looking -> never geocoded
    r3 = await latin_nonplace.try_opportunistic()  # geocoded but label fails verification
    return (r1 and r1["label"].startswith("Ganeshguri") and r2 is None and r3 is None
            and resolved._attempts == 0)  # opportunistic must NOT touch the ask/terminate budget
check("#EX backstop try_opportunistic: resolves a place, no-ops an accident description / unverified match, never counts an attempt",
      asyncio.run(_exotel_backstop_opportunistic()))

async def _exotel_services_facility_roundtrip():
    async def _resp(): return {"hospitals": [{"name": "GMCH", "lat": 26.164, "lng": 91.769, "phone": "011"}]}
    async def _no_routes(_o, _d): return None  # force the haversine fallback (hermetic, no HTTP)
    _EXSV.fetch_responders = _resp
    _EXSV.route_eta_minutes = _no_routes
    a = ExotelWebSocketAdapter(_FakeExotelWS([]), 16000)
    await a.send_json({"type": "request_facility", "requestId": "r1", "facilityType": "hospital", "location": {"lat": 26.150, "lng": 91.780}})
    got = await asyncio.wait_for(a._inbound.get(), 2); p = _json.loads(got["text"])
    return (p["type"] == "facility_result" and p["facility"]["name"] == "GMCH"
            and isinstance(p["facility"]["etaMinutes"], int))
check("#EX request_facility is answered server-side (reuses responder data + ETA) and injected as facility_result",
      asyncio.run(_exotel_services_facility_roundtrip()))

# ETA reuse: hospital/police use the app's REAL Google-Routes ETA when available;
# ambulance/fire/tow mirror matching.ts per-type haversine (tow 50 vs ambulance 40).
async def _exotel_eta_reuses_app_logic():
    resp = {
        "hospitals": [{"name": "H", "lat": 26.150, "lng": 91.780, "phone": "1", "traumaLevel": 1}],
        "ambulanceStations": [{"name": "A", "lat": 26.150, "lng": 91.780, "contactNumber": "2"}],
        "towingStations": [{"name": "T", "lat": 26.150, "lng": 91.780, "contactNumber": "3"}],
        "policeStations": [{"name": "P", "lat": 26.150, "lng": 91.780, "phone": "4"}],
    }
    pt = (26.24, 91.78)  # ~11 km north of the corridor
    async def _routes(_o, _d): return 42  # the app's real Routes ETA for hospital/police
    _EXSV.route_eta_minutes = _routes
    hosp = await _EXSV.nearest_facility(resp, "hospital", pt)
    amb = await _EXSV.nearest_facility(resp, "ambulance", pt)
    tow = await _EXSV.nearest_facility(resp, "tow", pt)
    # same straight-line distance, but tow (50 km/h) must be FASTER than ambulance (40 km/h)
    hospital_uses_routes = hosp["etaMinutes"] == 42
    haversine_per_type = amb["etaMinutes"] > tow["etaMinutes"]
    svc = await _EXSV.build_dispatch_update(resp, pt, set())
    no_fire_without_flag = "fire" not in svc and "ambulance" in svc and "hospital" in svc
    svc_fire = await _EXSV.build_dispatch_update(resp, pt, {"Fire"})
    return hospital_uses_routes and haversine_per_type and no_fire_without_flag and ("hospital" in svc_fire)
check("#EX ETA reuses the app's logic: Google-Routes for hospital/police, matching.ts per-type haversine for ambulance/tow",
      asyncio.run(_exotel_eta_reuses_app_logic()))

check("#EX browser HindiDispatcherSession is UNCHANGED (base GPS location tool); geocode override is isolated to ExotelHindiSession",
      HindiDispatcherSession._tool_get_current_location is DispatcherSession._tool_get_current_location
      and ExotelHindiSession._tool_get_current_location is not DispatcherSession._tool_get_current_location)

# Startup validation: passes on defaults, raises ExotelConfigError on hard misconfig.
import integrations.exotel.config as _EXCFG
def _exotel_config_validation():
    ok_default = True
    try:
        _EXCFG.validate()
    except _EXCFG.ExotelConfigError:
        ok_default = False
    _orig_rate = _EXCFG._RAW_SAMPLE_RATE
    _EXCFG._RAW_SAMPLE_RATE = "abc"
    raised_rate = False
    try:
        _EXCFG.validate()
    except _EXCFG.ExotelConfigError:
        raised_rate = True
    _EXCFG._RAW_SAMPLE_RATE = _orig_rate
    _orig_path = _EXCFG.EXOTEL_WS_PATH
    _EXCFG.EXOTEL_WS_PATH = "exotel/ws"  # missing leading slash
    raised_path = False
    try:
        _EXCFG.validate()
    except _EXCFG.ExotelConfigError:
        raised_path = True
    _EXCFG.EXOTEL_WS_PATH = _orig_path
    return ok_default and raised_rate and raised_path
check("#EX startup config validation passes on defaults; raises on bad EXOTEL_SAMPLE_RATE / EXOTEL_WS_PATH",
      _exotel_config_validation())

# /exotel/health payload reflects enabled + validation state.
from integrations.exotel.websocket import health_payload as _health_payload
def _exotel_health():
    d = _health_payload()  # disabled by default in the test env
    disabled_ok = (d["status"] == "disabled" and d["ok"] is False
                   and {"errors", "warnings", "config"} <= set(d))
    _orig_en = _EXCFG.EXOTEL_ENABLED
    _EXCFG.EXOTEL_ENABLED = True
    enabled_ok = (_health_payload()["status"] == "ok")
    _orig_rate = _EXCFG._RAW_SAMPLE_RATE
    _EXCFG._RAW_SAMPLE_RATE = "abc"
    m = _health_payload()
    misconf = (m["status"] == "misconfigured" and m["ok"] is False and bool(m["errors"]))
    _EXCFG._RAW_SAMPLE_RATE = _orig_rate
    _EXCFG.EXOTEL_ENABLED = _orig_en
    return disabled_ok and enabled_ok and misconf
check("#EX /exotel/health reports disabled / ok / misconfigured per enabled+validation state",
      _exotel_health())

# Every external call has a timeout + bounded retries: transient failures retry,
# 4xx client errors do not.
import types as _types
async def _exotel_http_retry():
    calls = {"n": 0}
    class _R:
        def __init__(self, s, p=None): self.status_code = s; self._p = p
        def json(self): return self._p
    class _CTransient:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def request(self, method, url, **kw):
            calls["n"] += 1
            if calls["n"] < 3:
                raise RuntimeError("transient")   # fail attempts 1 & 2
            return _R(200, {"ok": True})           # succeed on attempt 3
    class _C4xx:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def request(self, method, url, **kw):
            calls["n"] += 1
            return _R(404, None)
    _orig_httpx = _EXSV.httpx
    _orig_backoff = _EXSV.config.HTTP_BACKOFF
    _orig_retries = _EXSV.config.HTTP_RETRIES
    _EXSV.config.HTTP_BACKOFF = (0, 0, 0)  # no real sleeps in tests
    _EXSV.config.HTTP_RETRIES = 2          # 3 attempts total
    try:
        _EXSV.httpx = _types.SimpleNamespace(AsyncClient=_CTransient)
        got = await _EXSV._send("GET", "http://x", label="t")
        retried_ok = (got == {"ok": True} and calls["n"] == 3)
        calls["n"] = 0
        _EXSV.httpx = _types.SimpleNamespace(AsyncClient=_C4xx)
        got4 = await _EXSV._send("GET", "http://x", label="t")
        no_retry_4xx = (got4 is None and calls["n"] == 1)
    finally:
        _EXSV.httpx = _orig_httpx
        _EXSV.config.HTTP_BACKOFF = _orig_backoff
        _EXSV.config.HTTP_RETRIES = _orig_retries
    return retried_ok and no_retry_4xx
check("#EX external calls have timeout+retries: transient failures retry to success, 4xx does not retry",
      asyncio.run(_exotel_http_retry()))

# Structured logging tags each message with the per-call id (contextvar-scoped).
from integrations.exotel.logging_utils import get_logger as _ex_get_logger, set_call_id as _ex_set_call_id
def _exotel_call_id_logging():
    import logging as _lg
    cap = []
    class _H(_lg.Handler):
        def emit(self, r): cap.append(self.format(r))
    base = _lg.getLogger("exotel.test.cid"); h = _H(); h.setFormatter(_lg.Formatter("%(message)s"))
    base.addHandler(h); base.setLevel(_lg.INFO)
    log = _ex_get_logger("exotel.test.cid")
    _ex_set_call_id("cafef00d"); log.info("started")
    tagged = any("[call=cafef00d] started" in m for m in cap)
    cap.clear(); _ex_set_call_id("-"); log.info("untagged")
    untagged = any(m == "untagged" for m in cap)
    return tagged and untagged
check("#EX structured logging tags each message with the per-call id (and nothing when unset)",
      _exotel_call_id_logging())

# Protocol conformance: parse the EXACT documented Exotel AgentStream frames.
from integrations.exotel import protocol as _EXP
def _exotel_protocol_matches_spec():
    _b = _b64
    start = _EXP.parse_event({
        "event": "start", "sequence_number": "1", "stream_sid": "MZ1",
        "start": {"stream_sid": "MZ1", "call_sid": "CA1", "account_sid": "AC1",
                  "from": "+919876543210", "to": "+918000", "custom_parameters": {"k": "v"},
                  "media_format": {"encoding": "audio/x-raw", "sample_rate": "8000", "bit_rate": "16"}}})
    media = _EXP.parse_event({
        "event": "media", "sequence_number": "3", "stream_sid": "MZ1",
        "media": {"chunk": "2", "timestamp": "200", "payload": _b.b64encode(b"\x01\x02").decode()}})
    stop = _EXP.parse_event({"event": "stop", "stream_sid": "MZ1", "stop": {"reason": "callended"}})
    outm = _EXP.media_frame("MZ1", b"\x01\x02")
    return (start.kind == "start" and start.stream_sid == "MZ1" and start.call_sid == "CA1"
            and start.from_number == "+919876543210" and start.to_number == "+918000"
            and start.sample_rate == 8000 and start.custom_parameters == {"k": "v"}
            and media.kind == "media" and media.audio == b"\x01\x02" and stop.kind == "stop"
            and outm == {"event": "media", "media": {"payload": _b.b64encode(b"\x01\x02").decode()}, "stream_sid": "MZ1"})
check("#EX protocol parses the documented Exotel frames (start/media/stop, string sample_rate) + builds spec media out",
      _exotel_protocol_matches_spec())

# Exotel's default stream rate is 8 kHz (the start frame can still override it).
import integrations.exotel.audio_adapter as _EXAA
def _exotel_default_sample_rate():
    return (_EXAA.AudioAdapter().exotel_rate == 8000
            and ExotelWebSocketAdapter(_FakeExotelWS([]))._audio.exotel_rate == 8000
            and _EXCFG.summary()["sample_rate"] == "8000")
check("#EX default Exotel sample rate is 8000 Hz (Exotel's default; start frame overrides)",
      _exotel_default_sample_rate())

# Outbound audio must be framed to 320-byte multiples; sub-320 remainder buffers
# until more arrives, then is padded + flushed on call teardown.
async def _exotel_outbound_framing():
    ex = _FakeExotelWS([])
    a = ExotelWebSocketAdapter(ex, exotel_rate=24000)  # 24k == Bulbul rate => passthrough, no resample
    a.stream_sid = "SS"
    await a.send_bytes(b"\x01\x02" * 300)  # 600B -> emit 320, buffer 280
    await a.send_bytes(b"\x03\x04" * 60)   # +120 -> 400 -> emit 320, buffer 80
    await a.send_bytes(b"\x05\x06" * 50)   # +100 -> 180 -> no full frame
    mid = [f for f in ex.sent if f["event"] == "media"]
    await a.close()                        # final flush pads the 180B remainder to 320
    media = [f for f in ex.sent if f["event"] == "media"]
    all_aligned = all(len(_b64.b64decode(f["media"]["payload"])) % 320 == 0 for f in media)
    return all_aligned and len(mid) == 2 and len(media) == 3
check("#EX outbound audio is framed to 320-byte multiples (remainder buffered, then padded+flushed on close)",
      asyncio.run(_exotel_outbound_framing()))

async def _exotel_bargein_drops_buffer():
    ex = _FakeExotelWS([])
    a = ExotelWebSocketAdapter(ex, exotel_rate=24000); a.stream_sid = "SS"
    await a.send_bytes(b"\x01\x02" * 50)         # 100B buffered, below one frame
    await a.send_json({"type": "interrupted"})   # barge-in: drop buffer + send clear
    buf_cleared = len(a._out_buf) == 0
    clear_sent = any(f["event"] == "clear" for f in ex.sent)
    await a.close()
    no_media = not any(f["event"] == "media" for f in ex.sent)
    return buf_cleared and clear_sent and no_media
check("#EX barge-in (interrupted) drops buffered outbound audio and sends a clear frame",
      asyncio.run(_exotel_bargein_drops_buffer()))

# A latency summary is logged when the call ends.
async def _exotel_latency_summary():
    import logging as _lg
    cap = []
    class _H(_lg.Handler):
        def emit(self, r): cap.append(self.format(r))
    base = _lg.getLogger("exotel.session"); h = _H(); h.setFormatter(_lg.Formatter("%(message)s"))
    base.addHandler(h); base.setLevel(_lg.INFO)
    try:
        a = ExotelWebSocketAdapter(_FakeExotelWS([]))
        await a.close()
    finally:
        base.removeHandler(h)
    return any("[latency-summary]" in m for m in cap)
check("#EX a latency summary line is logged when the call ends",
      asyncio.run(_exotel_latency_summary()))

# Phone-call location: the geocoder extracts the place from a full spoken sentence
# (Nominatim can't), and the Exotel prompt drops the browser's map-pin instruction
# for accepting the caller's APPROXIMATE spoken location — browser prompt untouched.
from integrations.exotel.services import _clean_landmark as _EX_clean
from integrations.exotel.session import _phone_location_prompt as _EX_phoneprompt
from severity_engine.dispatcher_hindi import _hindi_system_prompt as _EX_hiprompt
def _exotel_location_extraction_and_prompt():
    clean_ok = (_EX_clean("I am injured near Ganeshguri").lower() == "ganeshguri"
                and _EX_clean("मैं गणेशगुड़ी के पास घायल हूँ") == "गणेशगुड़ी"
                and _EX_clean("Ganeshguri").lower() == "ganeshguri")  # clean input preserved
    base = _EX_hiprompt()
    phone = _EX_phoneprompt(base)
    prompt_ok = ("मैप-पिन बटन" in base                    # browser base still instructs map-pin
                 and "मैप-पिन बटन" not in phone           # phone path: instruction removed
                 and "यह एक असली फ़ोन कॉल है" in phone      # phone override present
                 and "अनुमानित लोकेशन को स्वीकार" in phone)  # accept approximate
    sess = _ex_session()  # wiring: the session applies the phone prompt to its gen configs
    wired = ("मैप-पिन बटन" not in sess._gen_config.system_instruction
             and "यह एक असली फ़ोन कॉल है" in sess._briefing_config.system_instruction)
    return clean_ok and prompt_ok and wired
check("#EX phone location: geocoder extracts place from a sentence; prompt drops map-pin for approximate (browser unchanged)",
      _exotel_location_extraction_and_prompt())

# Geocoding uses the stack's SELF-HOSTED Nominatim only (Google Places Text
# Search removed in the 2026-12 migration); app calls carry the internal token.
async def _exotel_nominatim_geocode():
    seen = []
    async def fake_send(method, url, **kw):
        seen.append(url)
        return [{"lat": "26.1530", "lon": "91.7810", "display_name": "Ganeshguri (Nominatim)"}]
    _orig_send = _EXSV._send
    _EXSV._send = fake_send
    try:
        r = await _EXSV.geocode_landmark("near Ganeshguri Big Bazaar")
    finally:
        _EXSV._send = _orig_send
    return (bool(r and abs(r["lat"] - 26.153) < 1e-6 and "Nominatim" in r["label"])
            and all(u.startswith(_EXSV.config.NOMINATIM_URL) for u in seen)
            and not hasattr(_EXSV, "_google_geocode"))
check("#EX geocoding resolves spoken landmarks via the self-hosted Nominatim only (no Google Places)",
      asyncio.run(_exotel_nominatim_geocode()))

async def _exotel_internal_token_header():
    captured = {}
    class _C:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def request(self, method, url, params=None, json=None, headers=None):
            captured[url] = headers or {}
            return SimpleNamespace(status_code=200, json=lambda: {})
    orig_client, orig_tok = _EXSV.httpx.AsyncClient, _EXSV.config.BACKEND_INTERNAL_TOKEN
    _EXSV.httpx.AsyncClient = _C; _EXSV.config.BACKEND_INTERNAL_TOKEN = "tok"
    try:
        await _EXSV._send("GET", f"{_EXSV.config.APP_BASE_URL}/api/aggregator/responders")
        await _EXSV._send("GET", f"{_EXSV.config.NOMINATIM_URL}/search")
    finally:
        _EXSV.httpx.AsyncClient, _EXSV.config.BACKEND_INTERNAL_TOKEN = orig_client, orig_tok
    app_h = captured[f"{_EXSV.config.APP_BASE_URL}/api/aggregator/responders"]
    nom_h = captured[f"{_EXSV.config.NOMINATIM_URL}/search"]
    return app_h.get("x-internal-token") == "tok" and "x-internal-token" not in nom_h
check("#EX app-bound service calls carry x-internal-token; third-party calls never do",
      asyncio.run(_exotel_internal_token_header()))

# Latency/UX: the opening line skips the LLM entirely (instant welcome, no 429 wait),
# and slow lookups speak a holding line so the caller never hears dead air.
async def _exotel_instant_opening_and_filler():
    s = _ex_session()
    s._opening_line_pending = True
    opening_skips_gemini = (await s._reason("(the call just connected)")) is None
    spoken = []
    async def _fake_speak(text, allow_bargein=True, **_kw):
        spoken.append((text, allow_bargein)); return True
    s._speak_or_fallback = _fake_speak
    async def _fake_lookup():
        return {"ok": True, "name": "GMCH Trauma Centre"}
    result = await s._speak_filler_during("एक पल... देख रहा हूँ।", _fake_lookup())
    filler_ok = (result == {"ok": True, "name": "GMCH Trauma Centre"}
                 and spoken == [("एक पल... देख रहा हूँ।", False)])  # spoken, uninterruptible
    distinct_fillers = (_EXsession_fillers("hospital") != _EXsession_fillers("mechanic")
                        and "अस्पताल" in _EXsession_fillers("hospital"))
    return opening_skips_gemini and filler_ok and distinct_fillers
from integrations.exotel.session import _FACILITY_FILLERS as _EX_FILLERS, _FACILITY_FILLER_DEFAULT as _EX_FILLER_DEF
def _EXsession_fillers(k): return _EX_FILLERS.get(k, _EX_FILLER_DEF)
check("#EX instant opening (no LLM call on the first turn) + spoken filler during slow lookups (no dead air)",
      asyncio.run(_exotel_instant_opening_and_filler()))

# ── Change 3: filler acknowledgment (rotation + cached playback + mutual excl.) ─
import severity_engine.dispatcher_hindi as _HI

class _FillerWS:
    def __init__(self): self.sent = []; self.query_params = {"locale": "hi-IN"}
    async def send_json(self, f): pass
    async def send_bytes(self, b): self.sent.append(b)
    async def receive(self): return {"type": "websocket.disconnect"}
    async def close(self): pass

async def _hi_filler_rotation_and_play():
    _HI._filler_pcm_cache.clear()
    for i, t in enumerate(_HI._FILLER_TEXTS):
        _HI._filler_pcm_cache[t] = b"\x01\x00" * (100 * (i + 1))  # fake cached PCM
    s = _HI.HindiDispatcherSession(_FillerWS())
    picks = [s._next_filler_text() for _ in range(6)]
    no_repeat = all(picks[i] != picks[i + 1] for i in range(len(picks) - 1))
    all_valid = all(p in _HI._FILLER_TEXTS for p in picks)
    before = len(s.websocket.sent)
    await s._play_filler()                     # streams cached PCM (never reads self._stt)
    played = len(s.websocket.sent) > before
    _HI._filler_pcm_cache.clear()
    return no_repeat and all_valid and played
check("#HI Change 3: filler rotates without immediate repeat + plays cached PCM (no per-turn synth, no STT read)",
      asyncio.run(_hi_filler_rotation_and_play()))

async def _hi_filler_synth_caches_once():
    # _synthesize_fillers hits Bulbul only for uncached texts; a mocked stream proves
    # the once-per-process caching (no live API).
    _HI._filler_pcm_cache.clear()
    calls = []
    class _FakeBulbul:
        async def speak(self, text):
            calls.append(text)
            yield b"\x02\x00" * 50
    await _HI._synthesize_fillers(_FakeBulbul())
    first = sorted(calls)
    await _HI._synthesize_fillers(_FakeBulbul())     # cache warm -> no more synths
    cached_all = all(t in _HI._filler_pcm_cache for t in _HI._FILLER_TEXTS)
    _HI._filler_pcm_cache.clear()
    return first == sorted(_HI._FILLER_TEXTS) and len(calls) == len(_HI._FILLER_TEXTS) and cached_all
check("#HI Change 3: fillers synthesized once per process and cached (second call hits no API)",
      asyncio.run(_hi_filler_synth_caches_once()))

async def _ex_filler_mutual_exclusion():
    a = ExotelWebSocketAdapter(_FakeExotelWS([]), 16000)
    s = ExotelHindiSession(a)
    spoke = []
    async def _fake_speak(t, allow_bargein=True): spoke.append(t); return True
    s._speak_or_fallback = _fake_speak
    async def _coro(): return {"ok": True}
    s._ack_filler_active = False
    r1 = await s._speak_filler_during("lookup filler", _coro())   # thinking filler NOT active -> speaks
    s._ack_filler_active = True
    r2 = await s._speak_filler_during("lookup filler", _coro())   # thinking filler active -> defers
    return r1 == {"ok": True} and r2 == {"ok": True} and spoke == ["lookup filler"]
check("#EX Change 3: Exotel lookup filler defers to the thinking-gap filler (at most one filler/turn)",
      asyncio.run(_ex_filler_mutual_exclusion()))

# ── Change 2: stream/pipeline the fast-path reply's sentences to Bulbul ────────
from severity_engine.sarvam_speech import _split_for_synthesis as _C2_split
def _change2_force_split():
    short = "ओह, समझ गया। कुल कितनी गाड़ियाँ थीं?"
    normal = _C2_split(short)                          # short -> one synthesis (unchanged)
    forced = _C2_split(short, force_sentences=True)    # pipelined -> one piece per sentence
    long_ = "क ख ग। " * 80                             # > cap -> splits either way (voice consistency)
    return normal == [short] and len(forced) == 2 and forced[0].startswith("ओह") and len(_C2_split(long_)) > 1
check("#HI Change 2: force_split pipelines a short reply into per-sentence pieces (non-force unchanged)",
      _change2_force_split())

async def _change2_pipeline_plumbing():
    s = _HI.HindiDispatcherSession(_FillerWS())
    seen = {}
    async def _fake_speak(text, force_split=False):
        seen["force_split"] = force_split
        yield b"\x00\x00" * 240
    s._tts.speak = _fake_speak
    await s._speak_or_fallback("जी। ठीक है।", allow_bargein=False, pipeline=True)
    fast = seen.get("force_split")
    seen.clear()
    await s._speak_or_fallback("जी।", allow_bargein=False, pipeline=False)
    slow = seen.get("force_split")
    return fast is True and slow is False
check("#HI Change 2: _speak_or_fallback forwards pipeline -> Bulbul force_split (fast path only)",
      asyncio.run(_change2_pipeline_plumbing()))

def _change2_guards_unchanged():
    s = _HI.HindiDispatcherSession(_FillerWS())
    non_fast_tool = s._compose_single_round_reply("ओह ठीक है", {"submit_incident"})  # tool guard -> None
    ack_has_question = s._compose_single_round_reply("क्या हुआ?", {"update_form_field"})  # '?' guard -> None
    # NOTE: an empty ack ALONE no longer bails (2026-08 Sarvam fix -- see the
    # empty-ack fast-path tests above). This session returns None only because a
    # non-accident session has nothing missing; the tool + '?' guards are what
    # this test pins.
    nothing_missing = s._compose_single_round_reply("ओह ठीक है", {"update_form_field"})  # no accident mode -> None
    return non_fast_tool is None and ack_has_question is None and nothing_missing is None
check("#HI Change 2: fast-path guards unchanged (non-fast tool / ack-with-'?' / empty ack all still fall back)",
      _change2_guards_unchanged())

# ── Novita reasoning layer (llm_reasoning.py) — replaced Sarvam-105b + Gemini
# fallback in the 2026-12 self-hosted migration. Same deterministic machinery
# around it; only the transport changed. All offline (fake HTTP client).
import os as _os
import json as _json2
import severity_engine.llm_reasoning as _SR
from severity_engine import llm_types as _T

def _novita_tool_mapping():
    decls = [{"name": "update_form_field", "description": "D", "parameters": {
        "type": "OBJECT", "properties": {
            "field": {"type": "STRING", "enum": ["a", "b"]},
            "n": {"type": "INTEGER"},
            "tags": {"type": "ARRAY", "items": {"type": "STRING"}},
        }, "required": ["field"]}}]
    t = _SR.tools_to_openai(decls)[0]
    p = t["function"]["parameters"]
    return (t["type"] == "function" and t["function"]["name"] == "update_form_field"
            and p["type"] == "object"
            and p["properties"]["field"]["type"] == "string" and p["properties"]["field"]["enum"] == ["a", "b"]
            and p["properties"]["n"]["type"] == "integer"
            and p["properties"]["tags"]["type"] == "array" and p["properties"]["tags"]["items"]["type"] == "string"
            and p["required"] == ["field"])
check("#LLM tool mapping: declaration dicts -> OpenAI tools (types lowercased, nesting preserved)",
      _novita_tool_mapping())

def _novita_history_mapping():
    hist = [
        _T.Content(role="user", parts=[_T.Part(text="मेरी कार टकरा गई")]),
        _T.Content(role="model", parts=[
            _T.Part(text="ओह"),
            _T.Part(function_call=_T.FunctionCall(id="c1", name="update_form_field", args={"field": "casualties", "value": "2"}))]),
        _T.Content(role="user", parts=[
            _T.Part(function_response=_T.FunctionResponse(id="c1", name="update_form_field", response={"ok": True, "next_question": "whether anyone is trapped"}))]),
    ]
    m = _SR.history_to_openai_messages(hist, "SYS")
    return (m[0] == {"role": "system", "content": "SYS"}
            and m[1] == {"role": "user", "content": "मेरी कार टकरा गई"}
            and m[2]["role"] == "assistant" and m[2]["tool_calls"][0]["id"] == "c1"
            and m[2]["tool_calls"][0]["function"]["name"] == "update_form_field"
            and _json2.loads(m[2]["tool_calls"][0]["function"]["arguments"]) == {"field": "casualties", "value": "2"}
            and m[3]["role"] == "tool" and m[3]["tool_call_id"] == "c1"
            and _json2.loads(m[3]["content"])["next_question"] == "whether anyone is trapped")
check("#LLM history mapping: llm_types.Content -> OpenAI messages (assistant tool_calls + tool msgs, ids matched)",
      _novita_history_mapping())

class _FakeStreamClient:
    """Fake httpx.AsyncClient for llm_generate: replays SSE lines, records the
    request body so the test can assert what was sent to Novita."""
    def __init__(self, lines, status=200):
        self.lines, self.status, self.body = lines, status, None
    def stream(self, method, url, headers=None, json=None):
        outer = self; outer.body = json
        class _Resp:
            status_code = outer.status
            async def aiter_lines(self):
                for l in outer.lines: yield l
            async def aread(self): return b'{"code":429}'
        class _Ctx:
            async def __aenter__(self): return _Resp()
            async def __aexit__(self, *a): return False
        return _Ctx()
    async def aclose(self): pass

def _sse(delta): return "data: " + _json2.dumps({"choices": [{"delta": delta}]})

async def _novita_stream_aggregation():
    _os.environ.setdefault("NOVITA_API_KEY", "test-key")
    c = _FakeStreamClient([
        _sse({"content": "ओह"}),
        _sse({"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "update_form_field", "arguments": ""}}]}),
        _sse({"tool_calls": [{"index": 0, "function": {"arguments": '{"field": "casualties", '}}]}),
        _sse({"tool_calls": [{"index": 0, "function": {"arguments": '"value": "2"}'}}]}),
        "data: " + _json2.dumps({"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}),
        "data: [DONE]",
    ])
    res = await _SR.llm_generate([{"role": "user", "content": "x"}], [], task="voice_hi", client=c)
    tc = res.tool_calls[0]
    return (res.text == "ओह" and tc.name == "update_form_field" and tc.id == "c1"
            and tc.args == {"field": "casualties", "value": "2"} and res.ok
            and c.body["model"] == _SR.model_for("voice_hi")
            and c.body.get("reasoning_effort") == "none"          # extended reasoning OFF for voice
            and c.body["stream_options"] == {"include_usage": True}
            and res.usage.get("prompt_tokens") == 10)
check("#LLM streaming aggregation: content + split-argument tool_calls -> normalized result; reasoning off; usage captured",
      asyncio.run(_novita_stream_aggregation()))

async def _novita_stream_malformed_raises():
    _os.environ.setdefault("NOVITA_API_KEY", "test-key")
    c = _FakeStreamClient([_sse({"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "update_form_field", "arguments": "{not json"}}]}), "data: [DONE]"])
    try:
        await _SR.llm_generate([{"role": "user", "content": "x"}], [], client=c)
        return False
    except _SR.LLMReasoningError:
        return True
check("#LLM malformed tool arguments -> LLMReasoningError (so the dispatcher can fall back)",
      asyncio.run(_novita_stream_malformed_raises()))

async def _novita_http_error_raises():
    _os.environ.setdefault("NOVITA_API_KEY", "test-key")
    try:
        await _SR.llm_generate([{"role": "user", "content": "x"}], [], client=_FakeStreamClient([], status=429))
        return False
    except _SR.LLMReasoningError as e:
        return "429" in str(e)
check("#LLM HTTP 429 -> LLMReasoningError carrying the status (counted as a quota hit by the dispatcher)",
      asyncio.run(_novita_http_error_raises()))

async def _novita_stream_dup_empty_args():
    _os.environ.setdefault("NOVITA_API_KEY", "test-key")
    c = _FakeStreamClient([
        _sse({"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "submit_incident", "arguments": ""}}]}),
        _sse({"tool_calls": [{"index": 0, "function": {"arguments": "{}"}}]}),
        _sse({"tool_calls": [{"index": 0, "function": {"arguments": "{}"}}]}),
        "data: [DONE]",
    ])
    res = await _SR.llm_generate([{"role": "user", "content": "x"}], [], client=c)
    return len(res.tool_calls) == 1 and res.tool_calls[0].name == "submit_incident" and res.tool_calls[0].args == {}
check("#LLM tolerates the duplicated-'{}' streaming quirk for no-arg tools (submit_incident)",
      asyncio.run(_novita_stream_dup_empty_args()))

if _os.environ.get("NOVITA_API_KEY") == "test-key":
    _os.environ.pop("NOVITA_API_KEY")  # never let the fake key leak into later (engine) tests

check("#LLM strips <think> blocks from content (a reasoning model must never be spoken aloud)",
      _SR._strip_think("<think>internal</think>ओह, ठीक है") == "ओह, ठीक है")

def _mk_reason_session():
    from severity_engine import dispatcher_hindi as dh
    s = dh.HindiDispatcherSession.__new__(dh.HindiDispatcherSession)
    s._history = [_T.Content(role="user", parts=[_T.Part(text="hi")])]
    s._turn_stats = {}; s._turn_backend = None; s._quota_hits = 0; s._llm_http = None
    s._openai_tools = []
    class _Cfg: system_instruction = "SYS"
    s._gen_config = _Cfg(); s._briefing_config = type("_B", (), {"system_instruction": "BRIEFING SYS"})()
    return s, dh

async def _patched_round(s, dh, fake, config=None, fallback="fb/model"):
    orig_gen, orig_fb = dh.llm_generate, dh.fallback_model_for
    dh.llm_generate = fake
    dh.fallback_model_for = lambda task: fallback
    try:
        return await s._reason_round(config)
    finally:
        dh.llm_generate, dh.fallback_model_for = orig_gen, orig_fb

async def _novita_retry_then_fallback_model():
    s, dh = _mk_reason_session()
    calls = []
    async def _fake(messages, tools, **k):
        calls.append(k.get("model"))
        if k.get("model") is None:
            raise dh.LLMReasoningError("HTTP 500")
        return _llm_result("जी")
    text, fcs, parts = await _patched_round(s, dh, _fake)
    # primary retried _LLM_ATTEMPTS times, then ONE try on the Novita fallback model
    return (text == "जी" and s._turn_backend == "novita-fb" and not fcs
            and "llm_fail" in s._turn_stats
            and calls == [None] * dh._LLM_ATTEMPTS + ["fb/model"])
check("#LLM primary retried N× then ONE fail-fast try on the Novita FALLBACK model (no other provider)",
      asyncio.run(_novita_retry_then_fallback_model()))

async def _novita_timeout_no_retry():
    s, dh = _mk_reason_session()
    calls = []
    async def _fake(messages, tools, **k):
        calls.append(k.get("model"))
        if k.get("model") is None:
            raise asyncio.TimeoutError()
        return _llm_result("जी")
    text, fcs, parts = await _patched_round(s, dh, _fake)
    return text == "जी" and calls == [None, "fb/model"]
check("#LLM primary TIMEOUT is not retried (1 attempt) -> straight to the fallback model (no stacked wait)",
      asyncio.run(_novita_timeout_no_retry()))

async def _novita_total_failure_returns_none():
    s, dh = _mk_reason_session()
    async def _fake(messages, tools, **k): raise dh.LLMReasoningError("down")
    return await _patched_round(s, dh, _fake) is None and await _patched_round(s, dh, _fake, fallback=None) is None
check("#LLM total failure (primary + fallback, or no fallback configured) -> None (caller speaks the apology line)",
      asyncio.run(_novita_total_failure_returns_none()))

async def _briefing_uses_generous_timeout_and_budget():
    s, dh = _mk_reason_session()
    seen = {}
    async def _fake(messages, tools, **k):
        seen["max_tokens"] = k.get("max_tokens"); seen["sys"] = messages[0]["content"]
        return _llm_result("आपातकालीन ब्रीफिंग")
    text, _, _ = await _patched_round(s, dh, _fake, config=s._briefing_config)
    return (text == "आपातकालीन ब्रीफिंग" and seen["max_tokens"] == dh._BRIEFING_MAX_OUTPUT_TOKENS
            and seen["sys"] == "BRIEFING SYS" and dh._BRIEFING_TIMEOUT_S > dh._LLM_TIMEOUT_S)
check("#LLM briefing turn uses the briefing prompt, its larger token budget and the generous timeout",
      asyncio.run(_briefing_uses_generous_timeout_and_budget())
      and __import__("severity_engine.dispatcher_hindi", fromlist=["_MAX_OUTPUT_TOKENS"])._MAX_OUTPUT_TOKENS <= 200)

def _fallback_never_same_as_primary():
    old = _os.environ.get("NOVITA_FALLBACK_MODEL")
    try:
        _os.environ["NOVITA_FALLBACK_MODEL"] = _SR.model_for("voice_hi")
        same = _SR.fallback_model_for("voice_hi")
        _os.environ["NOVITA_FALLBACK_MODEL"] = "off"
        off = _SR.fallback_model_for("voice_hi")
    finally:
        if old is None: _os.environ.pop("NOVITA_FALLBACK_MODEL", None)
        else: _os.environ["NOVITA_FALLBACK_MODEL"] = old
    return same is None and off is None
check("#LLM fallback model is never the primary itself, and can be switched off",
      _fallback_never_same_as_primary())

def _llm_json_no_key_is_none():
    old = _os.environ.pop("NOVITA_API_KEY", None)
    try:
        return _SR.llm_json("x", task="extract") is None
    finally:
        if old is not None: _os.environ["NOVITA_API_KEY"] = old
check("#LLM llm_json without NOVITA_API_KEY returns None (rules-only degraded mode, never raises)",
      _llm_json_no_key_is_none())

# ─────────────────────────────────────────────────────────────────────────────
# ASSAMESE (as-IN) voice dispatcher — Saaras STT + Bulbul v3 as-IN TTS (beta-gated
# on the Sarvam account; on-screen tts_text fallback until enabled) + shared Novita
# reasoning (2026-12 migration; previously ElevenLabs + Sarvam-105b), built by SUBCLASSING HindiDispatcherSession with ZERO
# edits to dispatcher_hindi.py. Shared-classifier touches are additive: the
# Hindi/English vehicle + glossary tests ABOVE still pass, proving those paths
# are byte-identical. ⚠ Assamese CONTENT is machine-authored, pending native review.
# ─────────────────────────────────────────────────────────────────────────────
from severity_engine import dispatcher_assamese as _asm
from severity_engine.dispatcher_hindi import _CANONICAL_QUESTIONS as _HI_CANON
from severity_engine.dispatch_briefing import build_briefing_instruction as _bbi

def _has_bengali(s):
    return any('ঀ' <= ch <= '৿' for ch in s)

# --- Canonical-question coverage (mirrors the Hindi coverage test above) ---
_as_uncovered = sorted(h for h in _needed_hints if h not in _asm._AS_CANONICAL_QUESTIONS)
check(f"#AS every REQUIRED_FIELDS hint has a canonical Assamese question (uncovered: {_as_uncovered})",
      not _as_uncovered)
check("#AS canonical-question KEY SET is identical to Hindi's (kept in lockstep)",
      set(_asm._AS_CANONICAL_QUESTIONS) == set(_HI_CANON))
check("#AS every canonical Assamese question is non-empty Bengali-Assamese script",
      all(v.strip() and _has_bengali(v) for v in _asm._AS_CANONICAL_QUESTIONS.values()))

# --- Shared glossary: Assamese translated, government word guarded ---
check("#AS glossary maps গাড়ী->car; চৰকাৰী->government (no spurious 'car')",
      "car" in classifier._translate_hindi("মোৰ গাড়ী") and
      "car" not in classifier._translate_hindi("চৰকাৰী চাকৰি"))

# --- Vehicle backstop: Assamese suffix-aware, false-positive-safe, EN/HI intact ---
check("#AS suffixed vehicles: কাৰ + ট্ৰাকৰ -> {car, truck}",
      _mentioned_vehicle_types("মোৰ কাৰ এখন ট্ৰাকৰ সৈতে খুন্দা মাৰিলে") == {"car", "truck"})
check("#AS stacked suffix: গাড়ীখন + বাছখনৰ -> {car, bus}",
      _mentioned_vehicle_types("গাড়ীখন বাছখনৰ লগত খুন্দা") == {"car", "bus"})
check("#AS same-type count: কাৰ ... কাৰখন -> car:2 (drives the Car vs Car override)",
      _vehicle_type_mention_counts("এখন কাৰত আন এখন কাৰখন খুন্দা").get("car") == 2)
check("#AS false-positive safety: কাৰণ/চৰকাৰ/কাৰতুছ/বাছনি name NO vehicle",
      all(_mentioned_vehicle_types(w) == set()
          for w in ("কি কাৰণত", "চৰকাৰী চাকৰি", "কাৰতুছ পোৱা গল", "প্ৰাৰ্থী বাছনি")))
check("#AS Assamese collision verb (খুন্দা) detected", _mentions_collision("দুখন গাড়ীৰ খুন্দা"))
check("#AS additions leave Hindi/English vehicle detection unchanged",
      _mentioned_vehicle_types("car collided with a truck") == {"car", "truck"} and
      _mentioned_vehicle_types("मेरी कार की ट्रक से टक्कर") == {"car", "truck"} and
      _mentioned_vehicle_types("सरकार की मदद चाहिए") == set() and
      _mentioned_vehicle_types("cargo truck accident") == {"truck"})

# --- Routing: Exotel as-IN -> ExotelAssameseSession; others unchanged ---
from integrations.exotel.session import make_exotel_session, ExotelWebSocketAdapter
class _FakeExotelWS: pass
def _mk_exotel(loc):
    return make_exotel_session(loc, ExotelWebSocketAdapter(_FakeExotelWS(), locale=loc))
check("#AS Exotel router: as-IN -> ExotelAssameseSession; hi/en/unknown unchanged",
      type(_mk_exotel("as-IN")).__name__ == "ExotelAssameseSession" and
      type(_mk_exotel("hi-IN")).__name__ == "ExotelHindiSession" and
      type(_mk_exotel("en-IN")).__name__ == "ExotelEnglishSession" and
      type(_mk_exotel("zz")).__name__ == "ExotelHindiSession")

# --- Session: STT/TTS/config wiring, and overrides live on the SUBCLASS only ---
_as_sess = _asm.AssameseDispatcherSession(_FakeWS())
check("#AS session wiring: as-IN language, Saaras STT, Bulbul as-IN TTS, Novita voice_as task, Assamese prompts",
      _as_sess.state.language == "as-IN" and _as_sess._language == "as-IN" and
      _as_sess._stt.__class__.__name__ == "SaarasStream" and _as_sess._stt._language == "as-IN" and
      _as_sess._tts.__class__.__name__ == "BulbulStream" and _as_sess._tts._language == "as-IN" and
      _as_sess._llm_task == "voice_as" and
      "অসমীয়া" in _as_sess._gen_config.system_instruction and
      "অসমীয়া" in _as_sess._briefing_config.system_instruction)
check("#AS overrides live on the subclass, not mutating HindiDispatcherSession (zero-Hindi-diff invariant)",
      issubclass(_asm.AssameseDispatcherSession, HindiDispatcherSession) and
      "_speak_or_fallback" in _asm.AssameseDispatcherSession.__dict__ and
      _asm.AssameseDispatcherSession._render_for_speech is not HindiDispatcherSession._render_for_speech)

# render_for_speech: repeated opener stripped (no two identical openers in a row)
_as_sess._last_opener = "ওহ..."
check("#AS render_for_speech strips a repeated opener",
      not _as_sess._render_for_speech("ওহ... আকৌ এটা কথা।").startswith("ওহ..."))

# _prewarm_fillers is a no-op (no Bulbul path for Assamese)
check("#AS _prewarm_fillers is a no-op", asyncio.run(_as_sess._prewarm_fillers()) is None)

# _speak_or_fallback swaps inherited Hindi error/notice lines for Assamese
import severity_engine.dispatcher_hindi as _dh
_orig_spk = _dh.HindiDispatcherSession._speak_or_fallback
_cap = {}
async def _fake_spk(self, text, allow_bargein=True, pipeline=False):
    _cap["t"] = text
    return True
_dh.HindiDispatcherSession._speak_or_fallback = _fake_spk
import os as _os_as
_saved_as_tts = _os_as.environ.get("ASSAMESE_TTS")
_os_as.environ["ASSAMESE_TTS"] = "on"   # exercise the Bulbul path (substitution happens before it)
try:
    asyncio.run(_as_sess._speak_or_fallback(_dh._REPROMPT_LINES[0])); _sub1 = _cap["t"]
    asyncio.run(_as_sess._speak_or_fallback("ঠিক আছে।")); _sub2 = _cap["t"]
finally:
    _dh.HindiDispatcherSession._speak_or_fallback = _orig_spk
    if _saved_as_tts is None: _os_as.environ.pop("ASSAMESE_TTS", None)
    else: _os_as.environ["ASSAMESE_TTS"] = _saved_as_tts
check("#AS _speak_or_fallback substitutes inherited Hindi error lines, passes others through",
      _sub1 == _asm._AS_LINE_SUBS[_dh._REPROMPT_LINES[0]] and _has_bengali(_sub1) and _sub2 == "ঠিক আছে।")

# Fast path composes an Assamese ack + canonical next-question
_as_sess.state.category = "Vehicle Collisions"
_as_sess.state.sub_type = "Car vs. Car Collision"
_as_sess.state.location = {"lat": 1, "lng": 1, "label": "x"}
_as_sess.state.description = "car crash"
_as_sess._accident_mode = True
_as_composed = _as_sess._compose_single_round_reply("", {"update_form_field"})
check("#AS single-round fast path composes an Assamese ack + canonical question",
      _as_composed is not None and "?" in _as_composed and _has_bengali(_as_composed))

# Assamese ambulance latch fires on এম্বুলেন্স (Hindi latch can't match it)
_as2 = _asm.AssameseDispatcherSession(_FakeWS())
_as2._accident_mode = True
_as2.state.caller_transcript = "মোৰ এম্বুলেন্স লাগে"
asyncio.run(_as2._apply_local_signals_from_transcript())
check("#AS ambulance latch fires on Assamese এম্বুলেন্স", _as2._ambulance_requested is True)

# --- Closing briefing: as-IN branch is Assamese and distinct from hi-IN ---
class _StF:
    def __init__(self):
        self.flags = {"Fire"}; self.flags_discussed = set()
_svc = {"ambulance": {"name": "A", "etaMinutes": 12}}
_bf_as = _bbi(_StF(), _svc, "as-IN"); _bf_hi = _bbi(_StF(), _svc, "hi-IN")
check("#AS closing briefing: as-IN branch is Assamese, distinct from hi-IN, names Assamese as delivery language",
      "এম্বুলেন্স" in _bf_as and "অসমীয়া" in _bf_as and _bf_as != _bf_hi)

# --- Bulbul as-IN availability gate (Sarvam beta access; verified live 2026-12:
# HTTP 400 "Please request beta access to as-IN"). Unavailable -> every reply is
# delivered as the SAME tts_text fallback a Bulbul failure uses (never silence,
# never a failing TTS handshake per turn). Available -> the inherited Bulbul path.
import os as _os
async def _as_speak_with_mode(mode):
    _saved = _os.environ.get("ASSAMESE_TTS")
    _os.environ["ASSAMESE_TTS"] = mode
    s = _asm.AssameseDispatcherSession(_FakeWS())
    s.websocket = _RecordingWS()
    s._ws_send_lock = asyncio.Lock()
    called = {"super": False}
    orig = _dh.HindiDispatcherSession._speak_or_fallback
    async def _fake_super(self, text, allow_bargein=True, pipeline=False):
        called["super"] = True; return True
    _dh.HindiDispatcherSession._speak_or_fallback = _fake_super
    try:
        await s._speak_or_fallback("ঠিক আছে।")
    finally:
        _dh.HindiDispatcherSession._speak_or_fallback = orig
        if _saved is None: _os.environ.pop("ASSAMESE_TTS", None)
        else: _os.environ["ASSAMESE_TTS"] = _saved
    return called["super"], [m for m in s.websocket.sent if m.get("type") == "tts_text"]
_off_super, _off_txt = asyncio.run(_as_speak_with_mode("off"))
_on_super, _on_txt = asyncio.run(_as_speak_with_mode("on"))
check("#AS Bulbul as-IN unavailable -> reply delivered as tts_text (no TTS call); available -> Bulbul path",
      _off_super is False and len(_off_txt) == 1 and _off_txt[0]["text"] == "ঠিক আছে।"
      and _on_super is True and not _on_txt)

# ─────────────────────────────────────────────────────────────────────────────
# ENGLISH TEXT-CHAT dispatcher (typed, no audio). TextChatSession SUBCLASSES
# DispatcherSession to REUSE its tool handlers / DispatcherState / next_question
# sequencing / submit gating / transcript backstop verbatim; reasoning is Novita
# (llm_reasoning.py, task "chat"). Additive — NO voice pipeline is touched (verified by the
# git-diff check in the build report, and by the reuse assertions here).
# ─────────────────────────────────────────────────────────────────────────────
import re
from severity_engine import dispatcher_chat as _chat
from severity_engine.llm_reasoning import (
    NormalizedResult as _NR,
    NormalizedToolCall as _NTC,
    LLMReasoningError as _SRE,
)

class _ChatFakeWS:
    def __init__(self): self.sent = []
    async def send_json(self, p): self.sent.append(p)

# REUSE (not reimplement): the shared machinery methods resolve to
# DispatcherSession's, not overridden copies. (_dispatch_tool is intentionally
# EXTENDED — it adds find_nearest_facility routing then delegates to the shared
# dispatcher for the 5 accident tools — so it is checked separately below.)
check("#CHAT TextChatSession subclasses DispatcherSession and REUSES shared handlers/sequencing/backstop",
      issubclass(_chat.TextChatSession, DispatcherSession) and all(
          getattr(_chat.TextChatSession, m) is getattr(DispatcherSession, m)
          for m in ("_compute_still_missing", "_state_block",
                    "_apply_local_signals_from_transcript", "_tool_search_incident_type",
                    "_tool_update_form_field", "_tool_get_current_location",
                    "_tool_submit_incident", "_is_critical", "_field_unanswered")))
# find_nearest_facility (general helpline lookup) is wired via HelplineToolsMixin,
# declared to the model, and _dispatch_tool delegates non-facility tools to super.
check("#CHAT find_nearest_facility tool is wired (general helpline lookup) + accident tools still declared",
      any(t["function"]["name"] == "find_nearest_facility" for t in
          _chat.tools_to_openai(_chat._TOOL_DECLARATIONS + _chat._FACILITY_DECLARATIONS))
      and hasattr(_chat.TextChatSession, "_tool_find_nearest_facility"))

# Deterministic-fallback question coverage: every hint _compute_still_missing can
# emit (3 essentials + every REQUIRED_FIELDS group hint) has an English question.
_chat_need = set(_needed_hints) | {
    "the incident type (call search_incident_type)",
    "the location (call get_current_location)",
    "a short description of what happened",
}
_chat_uncov = sorted(h for h in _chat_need if h not in _chat._CHAT_QUESTIONS_EN)
check(f"#CHAT every next_question hint has a deterministic English question (uncovered: {_chat_uncov})",
      not _chat_uncov)

# Flow at the tool level: gated submit, then submit succeeds; correct sequence.
async def _chat_flow():
    ws = _ChatFakeWS(); s = _chat.TextChatSession(ws)
    s.state.location = {"lat": 26.15, "lng": 91.78, "label": "NH-27"}
    def nq(): return s._state_block()["next_question"]
    order = [nq()]
    r_gated = await s._dispatch_tool("submit_incident", {})            # blocked (no type/description)
    await s._dispatch_tool("search_incident_type", {"description": "a car hit a truck"}); order.append(nq())
    await s._dispatch_tool("update_form_field", {"field": "description", "text_value": "Car hit a truck"}); order.append(nq())
    await s._dispatch_tool("update_form_field", {"field": "casualties", "number_value": 2}); order.append(nq())
    r_ok = await s._dispatch_tool("submit_incident", {})              # now allowed
    return order, r_gated, r_ok, s, ws
_c_order, _c_gated, _c_ok, _c_sess, _c_ws = asyncio.run(_chat_flow())
check("#CHAT submit is GATED until essentials present, then succeeds + emits the submitted frame",
      _c_gated["ok"] is False and "incident type" in _c_gated.get("error", "")
      and _c_ok["ok"] is True and _c_sess.state.submitted
      and any(f.get("type") == "submitted" for f in _c_ws.sent))
# The order is produced by the INHERITED _compute_still_missing/_state_block — the
# exact same objects the voice dispatcher uses (asserted above), so it matches
# voice by construction. Lock the concrete canonical sequence too.
check("#CHAT next_question sequence matches the shared (voice) order: type -> description -> injured -> null (fast-track)",
      _c_order == ["the incident type (call search_incident_type)",
                   "a short description of what happened",
                   "how many people are injured", None])
check("#CHAT form_update frames were emitted by the inherited tool handlers",
      sum(1 for f in _c_ws.sent if f.get("type") == "form_update") >= 3)

# Transcript backstop (INHERITED) sets a hazard flag from typed text alone.
async def _chat_backstop():
    ws = _ChatFakeWS(); s = _chat.TextChatSession(ws)
    s.state.caller_transcript = "there is a fire and someone is trapped"
    await s._apply_local_signals_from_transcript()
    return s.state.flags
_bf = asyncio.run(_chat_backstop())
check("#CHAT inherited transcript backstop flags hazards from typed text (Fire/Trapped)",
      "Fire" in _bf and "Trapped" in _bf)

# Reasoning turn: Novita SUCCESS dispatches shared tools + returns the reply.
async def _chat_reason_ok():
    ws = _ChatFakeWS(); s = _chat.TextChatSession(ws); s.state.location = {"lat": 1, "lng": 1, "label": "x"}
    calls = {"n": 0}
    async def fake(messages, tools, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return _NR("", [_NTC("c1", "update_form_field", {"field": "description", "text_value": "Car hit truck"})])
        return _NR("Thank you. How many vehicles were involved?", [])
    _orig = _chat.llm_generate; _chat.llm_generate = fake
    try:
        reply = await s._reason("a car hit a truck")
    finally:
        _chat.llm_generate = _orig
    return reply, ws
_r_ok, _r_ws = asyncio.run(_chat_reason_ok())
check("#CHAT Novita reasoning turn dispatches the shared tools (form_update sent) and returns the reply text",
      _r_ok and "vehicles" in _r_ok and any(f.get("type") == "form_update" for f in _r_ws.sent))

# Reasoning turn: Novita FAILURE (primary + fallback model) -> _reason returns None -> deterministic reply (never silence).
async def _chat_reason_fail():
    ws = _ChatFakeWS(); s = _chat.TextChatSession(ws); s.state.location = {"lat": 1, "lng": 1, "label": "x"}
    calls = []
    async def boom(messages, tools, **kw): calls.append(kw.get("model")); raise _SRE("down")
    _orig = _chat.llm_generate; _chat.llm_generate = boom
    try:
        reply = await s._reason("a car hit a truck")
    finally:
        _chat.llm_generate = _orig
    assert calls[-1] == _chat.fallback_model_for("chat") or _chat.fallback_model_for("chat") is None
    det = s._deterministic_reply()
    return reply, det
_rf, _det = asyncio.run(_chat_reason_fail())
check("#CHAT Novita failure -> _reason returns None; deterministic reply is a non-empty English question",
      _rf is None and bool(_det.strip()) and "?" in _det)

# Deterministic closing-briefing fallback: chat-appropriate text (notified line +
# SOPs + chat closing), NO ETA prose (cards show times), no voice wording.
def _chat_fallback_briefing():
    ws = _ChatFakeWS(); s = _chat.TextChatSession(ws)
    s.state.flags = {"Fire"}
    s._dispatch_info = {"ambulance": {"name": "108 Post", "etaMinutes": 12}}
    return s._compose_fallback_briefing()
_fb = _chat_fallback_briefing().lower()
check("#CHAT closing fallback: notified + follow-up + safety, NO ETA number, chat wording (no call/line/disconnect)",
      "notified" in _fb and "two hours" in _fb and "12" not in _fb
      and not re.search(r"\b(call|line|disconnect)\b", _fb))

# The chat closing INSTRUCTION (channel="chat") uses chat closing lines, tells the
# model not to restate ETAs, and the voice path is unchanged.
from severity_engine.dispatch_briefing import build_briefing_instruction as _bbi2, _CLOSING_CHAT
class _StCh:
    def __init__(self): self.flags = {"Fire"}; self.flags_discussed = set()
_svc_ch = {"ambulance": {"name": "A", "etaMinutes": 12}}
_ci = _bbi2(_StCh(), _svc_ch, "en-IN", channel="chat")
_vi = _bbi2(_StCh(), _svc_ch, "en-IN")  # default voice path
check("#CHAT briefing channel='chat' omits ETA numbers + uses chat closing lines; voice path unchanged",
      "12" not in _ci and _CLOSING_CHAT[0] in _ci
      and ("12" in _vi or "minutes" in _vi.lower()) and _CLOSING_CHAT[0] not in _vi)

# Pump routing: user_text queued, location_result resolves the pending future, dispatch_update sets ready.
async def _chat_pump():
    import json as _json
    ws = _ChatFakeWS(); s = _chat.TextChatSession(ws)
    frames = [
        {"text": _json.dumps({"type": "user_text", "text": "hello"})},
        {"text": _json.dumps({"type": "dispatch_update", "services": {"ambulance": {"name": "A", "etaMinutes": 5}}})},
        {"type": "websocket.disconnect"},
    ]
    it = iter(frames)
    async def receive():
        try: return next(it)
        except StopIteration:
            await asyncio.sleep(5); return {"type": "websocket.disconnect"}
    ws.receive = receive
    await s._pump()
    return s.state, s
_pst, _psess = asyncio.run(_chat_pump())
check("#CHAT pump routes user_text -> queue, dispatch_update -> ready+info, disconnect -> ended",
      _psess._inbound_text.get_nowait() == "hello" and _psess._dispatch_ready.is_set()
      and bool(_psess._dispatch_info) and _psess._ended.is_set())

# /ws/chat routing target: the endpoint (app.py) constructs THIS class; verify it
# constructs cleanly and is the reuse target (English, en-IN).
_route_sess = _chat.TextChatSession(_ChatFakeWS())
check("#CHAT /ws/chat routing target constructs (English en-IN, reuses DispatcherSession)",
      _route_sess.state.language == "en-IN" and isinstance(_route_sess, DispatcherSession))

# find_nearest_facility round-trip: with a location set, the tool sends a
# request_facility frame and resolves on the browser's facility_result (reusing
# the HelplineToolsMixin resolver via the chat pump).
async def _chat_facility_roundtrip():
    ws = _ChatFakeWS(); s = _chat.TextChatSession(ws)
    s.state.location = {"lat": 26.15, "lng": 91.78, "label": "NH-27"}
    task = asyncio.ensure_future(s._dispatch_tool("find_nearest_facility", {"facility_type": "hospital"}))
    for _ in range(50):
        await asyncio.sleep(0)
        req = next((f for f in ws.sent if f.get("type") == "request_facility"), None)
        if req:
            break
    handled = s._resolve_helpline_client_message("facility_result", {
        "requestId": req["requestId"],
        "facility": {"name": "GMCH", "distanceKm": 3.2, "etaMinutes": 6, "contactNumber": None, "note": None},
    })
    result = await task
    return req, handled, result
_freq, _fhandled, _fres = asyncio.run(_chat_facility_roundtrip())
check("#CHAT find_nearest_facility sends request_facility and returns the resolved facility to the model",
      _freq is not None and _freq.get("facilityType") == "hospital" and _fhandled is True
      and _fres.get("ok") is True and _fres.get("facility", {}).get("name") == "GMCH")

# Chat STAYS OPEN after the closing briefing: _deliver_briefing sends the summary
# + re-enables the input (status "listening") and does NOT send call_complete, so
# the user can keep asking follow-up questions (nearest hospital/mechanic/etc.).
async def _chat_stays_open():
    ws = _ChatFakeWS(); s = _chat.TextChatSession(ws)
    s.state.submitted = True
    s._dispatch_info = {"ambulance": {"name": "A", "etaMinutes": 8}}
    s._dispatch_ready.set()
    async def fake_reason(text, briefing=False): return "Your report is filed. Stay safe."
    s._reason = fake_reason
    await s._deliver_briefing()
    return ([f.get("type") for f in ws.sent],
            [f.get("state") for f in ws.sent if f.get("type") == "status"])
_frames, _states = asyncio.run(_chat_stays_open())
check("#CHAT closing briefing keeps the chat OPEN (re-enables input, NO call_complete)",
      "assistant_text" in _frames and "call_complete" not in _frames and "listening" in _states)

# A follow-up turn AFTER the briefing re-enables the input even though the
# incident is already submitted (so the input isn't stuck disabled).
async def _chat_followup_reenables():
    ws = _ChatFakeWS(); s = _chat.TextChatSession(ws)
    s.state.submitted = True
    s._briefing_delivered = True
    async def fake_reason(text, briefing=False): return "The nearest hospital is GMCH, ~6 min away."
    s._reason = fake_reason
    await s._turn("nearest hospital to me")
    return [f.get("state") for f in ws.sent if f.get("type") == "status"]
check("#CHAT a follow-up turn after the briefing re-enables the input (listening)",
      "listening" in asyncio.run(_chat_followup_reenables()))

# ── Self-hosted migration: auth guards on paid AI entry points ──────────────
import importlib as _il, os as _os
_os.environ["EXOTEL_WS_TOKEN"] = "tok-123"
import integrations.exotel.config as _exo_cfg
_il.reload(_exo_cfg)
check("#SELFHOST Exotel stream token: correct token accepted", _exo_cfg.ws_token_ok("tok-123"))
check("#SELFHOST Exotel stream token: wrong / missing token rejected",
      not _exo_cfg.ws_token_ok("tok-124") and not _exo_cfg.ws_token_ok(None) and not _exo_cfg.ws_token_ok(""))
check("#SELFHOST Exotel health reports token auth without leaking it",
      _exo_cfg.summary()["stream_auth"] == "token" and "tok-123" not in str(_exo_cfg.summary()))
_os.environ.pop("EXOTEL_WS_TOKEN", None); _il.reload(_exo_cfg)

import app as _app_mod
_os.environ["BACKEND_INTERNAL_TOKEN"] = "internal-xyz"; _os.environ["WS_AUTH"] = "on"
check("#SELFHOST internal LLM endpoints accept only the internal token",
      _app_mod._internal_ok("internal-xyz") and not _app_mod._internal_ok("nope") and not _app_mod._internal_ok(None))
_os.environ.pop("BACKEND_INTERNAL_TOKEN", None)
check("#SELFHOST internal LLM endpoints closed when no token is configured (auth on)",
      not _app_mod._internal_ok(None) and not _app_mod._internal_ok(""))
_os.environ.pop("WS_AUTH", None)
try:
    _app_mod.metrics_llm(None)
    _metrics_open = True
except Exception as _e:
    _metrics_open = getattr(_e, "status_code", None) != 401
check("#SELFHOST /metrics/llm refuses requests without the internal token", not _metrics_open)

import severity_engine.ws_auth as _wsa
_os.environ["WS_TICKET_SECRET"] = "s" * 40
_il.reload(_wsa)
import base64 as _b64, hmac as _hm, hashlib as _hl, json as _js, time as _t, secrets as _sec
def _mint(scope, exp_in=60, secret="s" * 40):
    # Same format as src/app/api/ws-ticket/route.ts
    body = _b64.urlsafe_b64encode(_js.dumps({"scope": scope, "exp": int(_t.time()) + exp_in,
           "nonce": _sec.token_urlsafe(16)}).encode()).decode().rstrip("=")
    sig = _b64.urlsafe_b64encode(_hm.new(secret.encode(), body.encode(), _hl.sha256).digest()).decode().rstrip("=")
    return f"{body}.{sig}"
_tk = _mint("dispatcher")
check("#SELFHOST WS ticket minted like the web route verifies", _wsa.verify_ticket(_tk, "dispatcher") is not None)
check("#SELFHOST WS ticket is single-use", _wsa.verify_ticket(_tk, "dispatcher") is None)
check("#SELFHOST WS ticket rejects wrong scope / expiry / forged signature / overlong TTL",
      _wsa.verify_ticket(_mint("voice"), "chat") is None
      and _wsa.verify_ticket(_mint("chat", exp_in=-5), "chat") is None
      and _wsa.verify_ticket(_mint("chat", secret="x" * 40), "chat") is None
      and _wsa.verify_ticket(_mint("chat", exp_in=3600), "chat") is None)
_os.environ.pop("WS_TICKET_SECRET", None)

# ── Novita tool-argument robustness (observed live: field omitted) ───────────
async def _field_inference():
    s = _hi_staged()
    r1 = await s._tool_update_form_field(flag_name="Trapped", flag_active=False)
    r2 = await s._tool_update_form_field(text_value="Car hit a truck")
    r3 = await s._tool_update_form_field(number_value=2)
    return s, r1, r2, r3
_fs, _r1, _r2, _r3 = asyncio.run(_field_inference())
check("#NOVITA update_form_field without `field` but with flag_name records the flag",
      _r1.get("ok") is True and "Trapped" in _fs.state.flags_discussed and "Trapped" not in _fs.state.flags)
check("#NOVITA update_form_field without `field` but with only text_value records the description",
      _r2.get("ok") is True and _fs.state.description == "Car hit a truck")
check("#NOVITA ambiguous bare number_value (vehicles vs casualties) is still rejected, never guessed",
      _r3.get("ok") is False and "field is required" in _r3.get("error", ""))


# ── #STT standalone /ws/voice on Novita: segmentation + ordering (network-free) ──
import math as _m, struct as _st
from severity_engine import voice_stream as _vs
def _tone(sec, amp=3000, f=220):
    n = int(16000 * sec)
    return b"".join(_st.pack("<h", int(amp * _m.sin(2 * _m.pi * f * i / 16000))) for i in range(n))
def _sil(sec):
    return b"\x00\x00" * int(16000 * sec)
_sg = _vs.Segmenter()
_segs = []
_audio = _sil(0.5) + _tone(1.5) + _sil(1.0) + _tone(2.0) + _sil(1.0)
for _i in range(0, len(_audio), 3200):
    _segs += _sg.feed(_audio[_i:_i + 3200])
_tail = _sg.flush()
check("#STT VAD splits two utterances at the pause, nothing left open",
      len(_segs) == 2 and _tail is None and all(1.4 < len(x) / 32000 < 2.8 for x in _segs))
_sg = _vs.Segmenter()
check("#STT VAD ignores a 100 ms click (no request for noise)",
      _sg.feed(_sil(0.5) + _tone(0.1) + _sil(1.5)) == [] and _sg.flush() is None)
_sg = _vs.Segmenter()
_speechy = (_tone(0.2) + _sil(0.06)) * 120          # ~31 s of fluent "syllables", no pause
_long = _sg.feed(_speechy)
_rest = _sg.flush()
check("#STT forced cut bounds segment length and loses no audio (disjoint, no overlap)",
      len(_long) == 1 and len(_long[0]) / 32000 <= _vs._MAX_SEGMENT_S + 0.05
      and _rest is not None and len(_long[0]) + len(_rest) == len(_speechy))
_sg = _vs.Segmenter()
_hum = _sg.feed(_sil(0.2) + _tone(8.0, amp=900))     # constant background hum, not speech
check("#STT constant background hum is absorbed by the adaptive noise floor (at most one short segment, not 8 s)",
      len(_hum) <= 1 and all(len(x) / 32000 < 3.0 for x in _hum) and not _sg.in_speech)
_sg = _vs.Segmenter()
_open = _sg.feed(_sil(0.3) + _tone(1.2))
check("#STT end-of-audio mid-utterance flushes the open segment", _open == [] and _sg.flush() is not None)

async def _stt_run(audio, fake):
    async def gen():
        for i in range(0, len(audio), 3200):
            yield audio[i:i + 3200]
    return [e async for e in _vs.stream_transcripts(gen(), "hi-IN", transcribe=fake)]
_os.environ["NOVITA_API_KEY"] = "test-dummy"
_calls = []
async def _fake_order(wav, lang, stats=None):
    n = len(_calls); _calls.append(lang)
    await asyncio.sleep(0.3 if n == 0 else 0.01)   # first segment finishes LAST
    return ["पहला वाक्य", "", "third"][n]
_three = _sil(0.3) + _tone(1.0) + _sil(1.0) + _tone(1.0) + _sil(1.0) + _tone(1.0) + _sil(0.2)
_ev = asyncio.run(_stt_run(_three, _fake_order))
check("#STT finals come out in audio order even when requests complete out of order; empty skipped",
      [e.get("text") for e in _ev] == ["पहला वाक्य", "third"] and all(e["type"] == "final" for e in _ev)
      and len(_calls) == 3 and _calls[0] == "hi-IN")
_n2 = []
async def _fake_fail(wav, lang, stats=None):
    _n2.append(1)
    if len(_n2) == 1:
        raise _vs.TranscriptionError("HTTP 503")
    return "second ok"
_ev = asyncio.run(_stt_run(_sil(0.3) + _tone(1.0) + _sil(1.0) + _tone(1.0) + _sil(1.0), _fake_fail))
check("#STT a failed segment yields an explicit error (no invented text) and later segments still arrive",
      [e["type"] for e in _ev] == ["error", "final"] and _ev[1]["text"] == "second ok")
check("#STT silence-only session sends no request and no events",
      asyncio.run(_stt_run(_sil(3.0), _fake_fail)) == [] and len(_n2) == 2)
_os.environ.pop("NOVITA_API_KEY", None)
def _raises_cred():
    try:
        asyncio.run(_stt_run(_sil(0.1), _fake_fail))
    except _vs.SpeechCredentialsError:
        return True
    return False
check("#STT missing NOVITA_API_KEY is reported as not configured (SpeechCredentialsError)", _raises_cred())

# ── #PUBLIC WS session caps (duration + concurrency) for the public HTTPS URL ──
class _CapWS:
    def __init__(self): self.sent, self.closed = [], None
    async def send_json(self, p): self.sent.append(p)
    async def close(self, code=1000): self.closed = code
async def _cap_checks():
    import app as _a
    w1 = _CapWS()
    _a._WS_MAX_SESSION_S["chat"] = 0.05
    await _a._run_bounded(w1, "chat", asyncio.sleep(5))
    w2 = _CapWS()
    _saved = _a._ws_active; _a._ws_active = _a._WS_MAX_CONCURRENT
    ran = []
    async def _never(): ran.append(1)
    await _a._run_bounded(w2, "dispatcher", _never())
    _a._ws_active = _saved
    w3 = _CapWS()
    async def _ok(): ran.append(2)
    await _a._run_bounded(w3, "voice", _ok())
    return w1, w2, w3, ran, _a._ws_active
_w1, _w2, _w3, _ran, _act = asyncio.run(_cap_checks())
check("#PUBLIC a WS session past its time limit is told so and closed (4408)",
      _w1.closed == 4408 and _w1.sent and "time limit" in _w1.sent[0]["message"])
check("#PUBLIC over the concurrent-session cap: refused with a message (4429), session never started",
      _w2.closed == 4429 and 1 not in _ran and "busy" in _w2.sent[0]["message"])
check("#PUBLIC a normal session runs and the active counter returns to its prior value",
      2 in _ran and _w3.closed is None and _act == 0)

# ═════════════════════════════════════════════════════════════════════════════
# CHAT RELIABILITY + LATENCY (2026-12 live chat eval) — network-free.
# Each case below reproduces a failure measured live against the REAL
# TextChatSession (fake browser, real Novita) — see dispatcher_chat.py comments.
# ═════════════════════════════════════════════════════════════════════════════
import asyncio as _cr_aio
from severity_engine import dispatcher_chat as _cr
from severity_engine.llm_reasoning import NormalizedResult as _CR_NR, NormalizedToolCall as _CR_NTC


class _CrWS:
    def __init__(self): self.sent = []
    async def send_json(self, p): self.sent.append(p)


def _cr_scripted(session, rounds):
    """Patch llm_generate with a scripted sequence; returns the call log."""
    log = []
    async def fake(messages, tools, **kw):
        log.append({"tools": bool(tools), "n": len(messages)})
        r = rounds[min(len(log) - 1, len(rounds) - 1)]
        return r
    return fake, log


async def _cr_run_reason(session, rounds, text):
    fake, log = _cr_scripted(session, rounds)
    orig = _cr.llm_generate
    _cr.llm_generate = fake
    try:
        reply = await session._reason(text)
    finally:
        _cr.llm_generate = orig
    return reply, log

# 1) A pure "nearest X?" question never feeds the incident-type backstop
#    (live: "petrol pump nearby" -> "Highway Petrol Pump / Fuel Station Fire").
check("#CHATFIX pure facility questions are recognised; incident narratives are not",
      _cr._is_pure_facility_query("Thanks. And is there a petrol pump nearby?")
      and _cr._is_pure_facility_query("nearest tow truck please")
      and _cr._is_pure_facility_query("Where's the nearest fire station?")
      and not _cr._is_pure_facility_query("My car broke down, where's the nearest mechanic?")
      and not _cr._is_pure_facility_query("There's a fire near the petrol pump")
      and not _cr._is_pure_facility_query("A car hit a truck and two people are hurt"))


async def _cr_facility_backstop():
    ws = _CrWS(); s = _cr.TextChatSession(ws)
    s.state.location = {"lat": 26.1, "lng": 91.8, "label": "x"}
    async def fake_turn(text, opening=False): pass
    s._turn = fake_turn
    async def no_loc(): return {"status": "already_have_location", **s.state.location}
    s._tool_get_current_location = no_loc
    for t in ("Thanks. And is there a petrol pump nearby?", "nearest tow truck please", None):
        s._inbound_text.put_nowait(t)
    async def recv():
        await _cr_aio.sleep(10); return {"type": "websocket.disconnect"}
    ws.receive = recv
    await s.run()
    return s.state.sub_type, s.state.caller_transcript
_cr_sub, _cr_tr = _cr_aio.run(_cr_facility_backstop())
check("#CHATFIX facility questions leave no bogus incident type (backstop not fed)",
      _cr_sub is None and "petrol" not in _cr_tr)

# 2) find_nearest_facility with an unexpected argument returns a result instead
#    of raising out of the turn (which used to kill the session).
async def _cr_facility_extra_arg():
    s = _cr.TextChatSession(_CrWS())   # no location -> needs_location, no browser round-trip
    return await s._dispatch_tool("find_nearest_facility", {"facility_type": "hospital", "location": "here"})
_cr_fx = _cr_aio.run(_cr_facility_extra_arg())
check("#CHATFIX find_nearest_facility ignores unknown args (no TypeError out of the turn)",
      isinstance(_cr_fx, dict) and _cr_fx.get("needs_location") is True)

# 3) search_incident_type says whether the type is ON THE FORM (live: the model
#    re-recorded it with update_form_field after almost every search).
async def _cr_search_flag():
    s = _cr.TextChatSession(_CrWS())
    conf = await s._dispatch_tool("search_incident_type", {"description": "my car collided with another car"})
    s2 = _cr.TextChatSession(_CrWS())
    low = await s2._dispatch_tool("search_incident_type", {"description": "a truck overturned"})
    return conf, low, s, s2
_cr_conf, _cr_low, _cr_s1, _cr_s2 = _cr_aio.run(_cr_search_flag())
check("#CHATFIX search_incident_type result carries recorded=true when applied, false when low-confidence",
      _cr_conf.get("recorded") is True and _cr_s1.state.sub_type == _cr_conf["subType"]
      and _cr_low.get("recorded") is False and _cr_s2.state.sub_type is None
      and "next_question" in _cr_conf)

# 4) Successful submit_incident -> fixed honest ack composed in code, NO extra round.
async def _cr_submit_once():
    ws = _CrWS(); s = _cr.TextChatSession(ws)
    s.state.location = {"lat": 26.1, "lng": 91.8, "label": "x"}
    await s._dispatch_tool("search_incident_type", {"description": "my car collided with another car"})
    s.state.description = "Two cars collided"; s.state.casualties = 2
    rounds = [_CR_NR("", [_CR_NTC("c1", "submit_incident", {})]),
              _CR_NR("SHOULD NOT BE USED", [])]
    reply, log = await _cr_run_reason(s, rounds, "please hurry")
    return reply, log, s, ws
_cr_rep, _cr_log, _cr_ss, _cr_sws = _cr_aio.run(_cr_submit_once())
check("#CHATFIX submit turn: one Novita round, code-composed honest ack (critical lead), submitted frame sent",
      len(_cr_log) == 1 and _cr_ss.state.submitted and "registered" in _cr_rep
      and "being arranged" in _cr_rep and "SHOULD NOT" not in _cr_rep
      and not re.search(r"dispatched|on its way|arriv", _cr_rep, re.I)
      and any(f.get("type") == "submitted" for f in _cr_sws.sent)
      and _cr_ss._history[-1].role == "model")

# A gated (refused) submit is NOT short-circuited: the model gets its next round.
async def _cr_submit_gated():
    s = _cr.TextChatSession(_CrWS())
    rounds = [_CR_NR("", [_CR_NTC("c1", "submit_incident", {})]), _CR_NR("Where did this happen?", [])]
    return await _cr_run_reason(s, rounds, "send help")
_cr_grep, _cr_glog = _cr_aio.run(_cr_submit_gated())
check("#CHATFIX refused submit (missing essentials) still gets the model's own reply",
      len(_cr_glog) == 2 and _cr_grep == "Where did this happen?")

# 5) Fast path: ack written WITH successful form-filling calls + routine
#    next_question -> canonical question appended in code (one round).
async def _cr_fast():
    s = _cr.TextChatSession(_CrWS())
    s.state.location = {"lat": 26.1, "lng": 91.8, "label": "x"}
    await s._dispatch_tool("search_incident_type", {"description": "my car collided with another car"})
    s.state.description = "Two cars collided"
    rounds = [_CR_NR("Thank you, I've noted that.", [_CR_NTC("c1", "update_form_field",
                     {"field": "casualties", "number_value": 0})]), _CR_NR("SECOND ROUND", [])]
    reply, log = await _cr_run_reason(s, rounds, "nobody is hurt")
    nq = s._state_block()["next_question"]
    return reply, log, nq
_cr_frep, _cr_flog, _cr_fnq = _cr_aio.run(_cr_fast())
check("#CHATFIX fast path: one round, model ack + canonical next question from code",
      len(_cr_flog) == 1 and _cr_frep.startswith("Thank you, I've noted that.")
      and _cr_frep.endswith(_cr._CHAT_QUESTIONS_EN[_cr_fnq]) and "SECOND" not in _cr_frep)

# Fast-path guards: no ack text / ack with a question / failed tool / essential
# hint / non-form tool -> normal second round.
async def _cr_fast_guards():
    out = []
    cases = [
        ("", [_CR_NTC("c1", "update_form_field", {"field": "casualties", "number_value": 0})], True),
        ("Okay. Anyone hurt?", [_CR_NTC("c1", "update_form_field", {"field": "casualties", "number_value": 0})], True),
        ("Okay.", [_CR_NTC("c1", "update_form_field", {"number_value": 3})], True),        # ok:False
        ("Okay.", [_CR_NTC("c1", "update_form_field", {"field": "casualties", "number_value": 0})], False),  # no type yet -> essential hint
        ("Okay.", [_CR_NTC("c1", "search_incident_categories", {})], True),
    ]
    for text, calls, with_type in cases:
        s = _cr.TextChatSession(_CrWS())
        s.state.location = {"lat": 26.1, "lng": 91.8, "label": "x"}
        if with_type:
            await s._dispatch_tool("search_incident_type", {"description": "my car collided with another car"})
            s.state.description = "Two cars collided"
        reply, log = await _cr_run_reason(s, [_CR_NR(text, calls), _CR_NR("MODEL REPLY", [])], "x")
        out.append((len(log), reply))
    return out
_cr_guards = _cr_aio.run(_cr_fast_guards())
check("#CHATFIX fast-path guards fall back to the model's second round",
      all(n == 2 and r == "MODEL REPLY" for n, r in _cr_guards))

# 6) Tool-round budget exhausted -> one final round WITHOUT tools (forced text),
#    never the context-blind deterministic question (live: bus-overturn turn hit
#    5 browse rounds and the user was asked "what happened?" again).
async def _cr_budget():
    s = _cr.TextChatSession(_CrWS())
    browse = _CR_NR("", [_CR_NTC("c", "search_incident_categories", {})])
    rounds = [browse] * _cr._MAX_TOOL_ROUNDS + [_CR_NR("I've noted a bus overturn — where did it happen?", [])]
    return await _cr_run_reason(s, rounds, "a bus overturned")
_cr_brep, _cr_blog = _cr_aio.run(_cr_budget())
check("#CHATFIX round budget exhausted -> final forced-text round (no tools) supplies the reply",
      len(_cr_blog) == _cr._MAX_TOOL_ROUNDS + 1 and _cr_blog[-1]["tools"] is False
      and all(c["tools"] for c in _cr_blog[:-1]) and _cr_brep.startswith("I've noted a bus overturn"))

# 7) Opening is code-composed (no Novita round), greeting first, mirrored in history.
async def _cr_opening():
    ws = _CrWS(); s = _cr.TextChatSession(ws)
    calls = []
    async def boom(*a, **k): calls.append(1); raise AssertionError("no LLM for the opening")
    orig = _cr.llm_generate; _cr.llm_generate = boom
    async def loc():
        s.state.location = {"lat": 26.1, "lng": 91.8, "label": "Khanapara"}
        return {"status": "ok", **s.state.location}
    s._tool_get_current_location = loc
    s._inbound_text.put_nowait(None)
    async def recv():
        await _cr_aio.sleep(10); return {"type": "websocket.disconnect"}
    ws.receive = recv
    try:
        await s.run()
    finally:
        _cr.llm_generate = orig
    texts = [f["text"] for f in ws.sent if f.get("type") == "assistant_text"]
    return calls, texts, s, [f.get("state") for f in ws.sent if f.get("type") == "status"]
_cr_ocalls, _cr_otexts, _cr_os, _cr_ostates = _cr_aio.run(_cr_opening())
check("#CHATFIX opening: no Novita call, welcome line first, location confirmed, input enabled, in history",
      not _cr_ocalls and len(_cr_otexts) == 1 and _cr_otexts[0].startswith(_cr._OPENING_TEXT)
      and "Khanapara" in _cr_otexts[0] and "listening" in _cr_ostates
      and _cr_os._history[-1].role == "model" and _cr_os._history[-1].parts[0].text == _cr_otexts[0])
check("#CHATFIX opening without location asks for pin / typed place",
      _cr._opening_reply(None).startswith(_cr._OPENING_TEXT) and "pin" in _cr._opening_reply(None))

# 8) Typed landmark -> approximate location via self-hosted Nominatim only.
check("#CHATFIX landmark queries: whole text, then area names before road words",
      _cr._landmark_queries("GS Road, Khanapara, near the flyover")[:3]
      == ["GS Road, Khanapara, near the flyover", "Khanapara", "GS Road"])

import integrations.exotel.services as _cr_geo, integrations.exotel.config as _cr_geocfg
async def _cr_landmark(nominatim_url, hits):
    seen = []
    async def fake_geo(q):
        seen.append(q); return hits.get(q)
    orig_geo, orig_url = _cr_geo.geocode_landmark, _cr_geocfg.NOMINATIM_URL
    _cr_geo.geocode_landmark = fake_geo; _cr_geocfg.NOMINATIM_URL = nominatim_url
    try:
        s = _cr.TextChatSession(_CrWS())
        r = await s._dispatch_tool("set_location_from_landmark", {"place": "GS Road, Khanapara, near the flyover"})
    finally:
        _cr_geo.geocode_landmark, _cr_geocfg.NOMINATIM_URL = orig_geo, orig_url
    return r, s.state.location, seen
_cr_hit = {"Khanapara": {"lat": 26.125, "lng": 91.81, "label": "Khanapara, Dispur"}}
_cr_lr, _cr_lloc, _cr_lseen = _cr_aio.run(_cr_landmark("http://nominatim:8080", _cr_hit))
check("#CHATFIX typed landmark sets an APPROXIMATE location from the self-hosted lookup",
      _cr_lr.get("ok") is True and _cr_lr.get("approximate") is True
      and _cr_lloc == {"lat": 26.125, "lng": 91.81, "label": "Khanapara, Dispur"} and _cr_lseen[-1] == "Khanapara")
_cr_lr2, _cr_lloc2, _cr_lseen2 = _cr_aio.run(_cr_landmark("http://nominatim:8080", {}))
check("#CHATFIX typed landmark not found -> ok:false, nothing recorded (never invented)",
      _cr_lr2.get("ok") is False and _cr_lloc2 is None and len(_cr_lseen2) <= 4)
_cr_lr3, _cr_lloc3, _cr_lseen3 = _cr_aio.run(_cr_landmark("https://nominatim.openstreetmap.org", _cr_hit))
check("#CHATFIX typed landmark never queries the PUBLIC Nominatim",
      _cr_lr3.get("ok") is False and _cr_lloc3 is None and not _cr_lseen3)
check("#CHATFIX set_location_from_landmark is declared to the chat model",
      any(t["function"]["name"] == "set_location_from_landmark" for t in _cr.TextChatSession(_CrWS())._openai_tools))

# 9) update_form_field with the borrowed `description=` parameter (live,
#    hy4-flash) records the description instead of a TypeError + retry loop.
async def _cr_desc_alias():
    s = _cr.TextChatSession(_CrWS())
    r1 = await s._dispatch_tool("update_form_field", {"field": "description", "description": "Bike fell on NH-27"})
    r2 = await s._dispatch_tool("update_form_field", {"field": "casualties", "value": "2", "location": "x"})
    return r1, r2, s
_cr_d1, _cr_d2, _cr_ds = _cr_aio.run(_cr_desc_alias())
check("#CHATFIX update_form_field(description=...) alias records the description (no TypeError)",
      _cr_d1.get("ok") is True and _cr_ds.state.description == "Bike fell on NH-27")
check("#CHATFIX update_form_field value alias + unknown arg: value applied, unknown arg reported not fatal",
      _cr_d2.get("ok") is True and _cr_ds.state.casualties == 2 and _cr_d2.get("ignored_arguments") == ["location"])
# 10) A map pin / GPS replaces an APPROXIMATE typed-landmark location (live: the
#     pin was ignored as "already_have_location" and the model said "pin recorded").
async def _cr_pin_over_approx(browser_has_pin):
    ws = _CrWS(); s = _cr.TextChatSession(ws)
    s.state.location = {"lat": 26.09, "lng": 91.87, "label": "Jorabat"}; s._location_approx = True
    task = _cr_aio.ensure_future(s._dispatch_tool("get_current_location", {}))
    for _ in range(50):
        await _cr_aio.sleep(0)
        req = next((f for f in ws.sent if f.get("type") == "request_location"), None)
        if req:
            break
    fut = s._pending_location.pop(req["requestId"])
    if browser_has_pin:
        s.state.location = {"lat": 26.12, "lng": 91.88, "label": "pin"}
        fut.set_result({"status": "ok", **s.state.location})
    else:
        fut.set_result({"status": "unavailable", "error": "denied"})
    return await task, s
_cr_p1, _cr_ps1 = _cr_aio.run(_cr_pin_over_approx(True))
_cr_p2, _cr_ps2 = _cr_aio.run(_cr_pin_over_approx(False))
check("#CHATFIX map pin replaces an approximate typed location; no pin keeps it and says so",
      _cr_p1.get("status") == "ok" and _cr_ps1.state.location["label"] == "pin" and not _cr_ps1._location_approx
      and _cr_p2.get("kept_approximate_location") == "Jorabat" and _cr_ps2.state.location["label"] == "Jorabat"
      and _cr_ps2._location_approx)

def _cr_approx_ack():
    s = _cr.TextChatSession(_CrWS())
    s.state.location = {"lat": 26.1, "lng": 91.8, "label": "Khanapara, Dispur"}; s._location_approx = True
    return s._compose_submit_reply("")
check("#CHATFIX submit ack is honest that a typed location is approximate",
      "Khanapara, Dispur as the approximate location" in _cr_approx_ack())
check("#CHATFIX unpunctuated typed place also tries the bare area name",
      "Khanapara" in _cr._landmark_queries("GS Road Khanapara flyover"))

# 11) Low-confidence search hands over the candidate categories' real subtype
#     lists (live: the model otherwise browsed category by category, 2-4 rounds).
async def _cr_lowconf_lists():
    s = _cr.TextChatSession(_CrWS())
    return await s._dispatch_tool("search_incident_type", {"description": "a truck overturned"})
_cr_ll = _cr_aio.run(_cr_lowconf_lists())
check("#CHATFIX low-confidence search includes real subtype lists for its candidate categories",
      _cr_ll.get("recorded") is False and _cr_ll.get("subtypes_by_category")
      and all(_cr_ll["subtypes_by_category"][c] == _cr.classifier.get_subtypes_for(c) for c in _cr_ll["subtypes_by_category"])
      and len(_cr_ll["subtypes_by_category"]) <= 2)
# 12) A type already put on the form by the transcript backstop is surfaced on a
#     low-confidence search so the model can replace a wrong one (live: Hinglish
#     "bahut blood aa raha hai" -> "Diabetic Hypoglycaemic Episode" stayed).
async def _cr_cur_type():
    s = _cr.TextChatSession(_CrWS())
    s.state.sub_type, s.state.category = "Diabetic Hypoglycaemic Episode", "Breakdown & Cargo"
    return await s._dispatch_tool("search_incident_type", {"description": "a truck overturned"})
_cr_ct = _cr_aio.run(_cr_cur_type())
check("#CHATFIX low-confidence search reports the type already on the form so a wrong one can be replaced",
      _cr_ct.get("recorded") is False and _cr_ct.get("currently_recorded_type") == "Diabetic Hypoglycaemic Episode")
# ═════ end CHAT RELIABILITY + LATENCY ═════

# ── #CLS symptom words never decide incident TYPE (blood/bleeding, 2026-12-12) ──
_cb = classifier.classify({"description": "bahut blood aa raha hai"})
check("#CLS 'bahut blood aa raha hai' is NOT classified as a diabetic episode (symptom, not type)",
      _cb.record is None or "Diabetic" not in _cb.record.get("subType", ""))
_cd = classifier.classify({"description": "diabetic driver lost consciousness from low sugar"})
check("#CLS Diabetic Hypoglycaemic Episode still findable by its own words",
      _cd.record is not None and _cd.record.get("subType") == "Diabetic Hypoglycaemic Episode")

# ── Voice latency (2026-12): Novita keep-alive reuse + speculative round 0 ─────
# Network-free. Live before/after numbers: transport-sahayak-bench/voice/.
import asyncio as _lat_asyncio
import time as _lat_time
import httpx as _lat_httpx
from severity_engine import llm_reasoning as _LAT_LR
from severity_engine import dispatcher_hindi as _LAT_DH
from severity_engine import llm_types as _LAT_T

class _LatStreamClient:
    """Fake httpx client whose SSE body continues after `data: [DONE]`; records
    how much of the body was consumed (a fully-read body is what lets httpcore
    return the keep-alive connection to the pool)."""
    def __init__(self, lines, tail, tail_sleep=0.0):
        self.lines, self.tail, self.tail_sleep, self.consumed_tail = lines, tail, tail_sleep, 0
    def stream(self, method, url, headers=None, json=None):
        outer = self
        class _Resp:
            status_code = 200
            async def aiter_lines(self):
                for l in outer.lines:
                    yield l
                for l in outer.tail:
                    if outer.tail_sleep:
                        await _lat_asyncio.sleep(outer.tail_sleep)
                    outer.consumed_tail += 1
                    yield l
        class _Ctx:
            async def __aenter__(self): return _Resp()
            async def __aexit__(self, *a): return False
        return _Ctx()

def _lat_sse(delta):
    import json as _j
    return "data: " + _j.dumps({"choices": [{"delta": delta}]})

async def _lat_drain_reads_tail():
    _os.environ["NOVITA_API_KEY"] = "test-key"
    try:
        c = _LatStreamClient([_lat_sse({"content": "ठीक है।"}), "data: [DONE]"], ["", ""])
        res = await _LAT_LR.llm_generate([{"role": "user", "content": "x"}], [], client=c)
        return res.text == "ठीक है।" and c.consumed_tail == 2
    finally:
        _os.environ.pop("NOVITA_API_KEY", None)
check("#LATENCY llm_generate reads the HTTP body to EOF after [DONE] (connection can be reused)",
      _lat_asyncio.run(_lat_drain_reads_tail()))

async def _lat_drain_is_bounded():
    _os.environ["NOVITA_API_KEY"] = "test-key"
    try:
        c = _LatStreamClient([_lat_sse({"content": "जी।"}), "data: [DONE]"], [""], tail_sleep=30.0)
        t = _lat_time.monotonic()
        res = await _LAT_LR.llm_generate([{"role": "user", "content": "x"}], [], client=c)
        return res.text == "जी।" and _lat_time.monotonic() - t < _LAT_LR._DRAIN_AFTER_DONE_S + 0.5
    finally:
        _os.environ.pop("NOVITA_API_KEY", None)
check("#LATENCY a server holding the stream open after [DONE] costs at most the bounded drain, result intact",
      _lat_asyncio.run(_lat_drain_is_bounded()))

async def _lat_client_keepalive():
    c = _LAT_LR.voice_http_client(7.0)
    try:
        pool = c._transport._pool
        return pool._keepalive_expiry >= 60 and c.timeout.read == 7.0
    finally:
        await c.aclose()
check("#LATENCY voice Novita client keeps idle connections far beyond httpx's 5 s default (a turn is longer than 5 s)",
      _lat_asyncio.run(_lat_client_keepalive()))

class _LatFakeSTT:
    """Scripted SaarasStream: (delay_s, event) pairs, then silence (None)."""
    def __init__(self, script):
        self.script = list(script)
    async def get_event(self, timeout):
        if self.script:
            delay, ev = self.script.pop(0)
            await _lat_asyncio.sleep(delay)
            return ev
        await _lat_asyncio.sleep(timeout)
        return None
    def drain_events(self):
        pass

class _LatLLM:
    def __init__(self, results, delay=0.0):
        self.results, self.delay, self.calls = list(results), delay, []
    async def __call__(self, messages, tools, **kw):
        self.calls.append(messages)
        await _lat_asyncio.sleep(self.delay)
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

def _lat_session():
    s = _fresh_hindi_session()
    s._llm_http = object()          # prefetch requires the per-session client (never used by the fake)
    s._opening_line_pending = False
    s._history = [_LAT_T.Content(role="user", parts=[_LAT_T.Part(text="(call connected)")]),
                  _LAT_T.Content(role="model", parts=[_LAT_T.Part(text="कहिए, मैं आपकी किस तरह मदद कर सकता हूँ?")])]
    return s

def _lat_last_user(messages):
    return [m for m in messages if m["role"] == "user"][-1]["content"]

async def _lat_prefetch_used_once():
    s = _lat_session()
    s._stt = _LatFakeSTT([(0.0, {"kind": "speech_start"}), (0.0, {"kind": "speech_end"}),
                          (0.0, {"kind": "transcript", "text": "मेरी कार ट्रक से टकरा गई"})])
    fake = _LatLLM([_llm_result("ओह... समझ गया।")], delay=0.2)
    orig = _LAT_DH.llm_generate
    _LAT_DH.llm_generate = fake
    try:
        text = await s._collect_user_utterance()
        started_during_grace = len(fake.calls) == 1     # sent before the grace window closed
        reply = await s._reason(text)
    finally:
        _LAT_DH.llm_generate = orig
    return (text == "मेरी कार ट्रक से टकरा गई" and started_during_grace and len(fake.calls) == 1
            and _lat_last_user(fake.calls[0]) == text and reply == "ओह... समझ गया।"
            and "llm_prefetch_head" in s._turn_stats and s._llm_prefetch is None)
check("#LATENCY speculative round 0 is sent at the final transcript (during the grace window) and used once, not re-sent",
      _lat_asyncio.run(_lat_prefetch_used_once()))

async def _lat_prefetch_restarts_when_caller_continues():
    s = _lat_session()
    s._stt = _LatFakeSTT([(0.0, {"kind": "speech_start"}), (0.0, {"kind": "speech_end"}),
                          (0.0, {"kind": "transcript", "text": "दो गाड़ियाँ थीं"}),
                          (0.1, {"kind": "speech_start"}), (0.0, {"kind": "speech_end"}),
                          (0.0, {"kind": "transcript", "text": "मेरी बाइक और एक ऑटो"})])
    fake = _LatLLM([], delay=0.5)
    async def _by_text(messages, tools, **kw):
        fake.calls.append(messages)
        await _lat_asyncio.sleep(fake.delay)
        return _llm_result("STALE" if _lat_last_user(messages) == "दो गाड़ियाँ थीं" else "जी, समझ गया।")
    orig = _LAT_DH.llm_generate
    _LAT_DH.llm_generate = _by_text
    try:
        text = await s._collect_user_utterance()
        first = s._llm_prefetch
        reply = await s._reason(text)
    finally:
        _LAT_DH.llm_generate = orig
    return (text == "दो गाड़ियाँ थीं मेरी बाइक और एक ऑटो" and len(fake.calls) == 2
            and _lat_last_user(fake.calls[0]) == "दो गाड़ियाँ थीं"            # speculative, then cancelled
            and _lat_last_user(fake.calls[1]) == text and first is not None
            and reply == "जी, समझ गया।")                                     # never the stale reply
check("#LATENCY caller keeps talking after a pause -> stale speculative request cancelled, full utterance reasoned",
      _lat_asyncio.run(_lat_prefetch_restarts_when_caller_continues()))

async def _lat_prefetch_mismatch_not_used():
    s = _lat_session()
    sent = []
    async def _by_text(messages, tools, **kw):
        sent.append(_lat_last_user(messages))
        await _lat_asyncio.sleep(0.05)
        return _llm_result("WRONG" if _lat_last_user(messages) == "कुछ और" else "ठीक है।")
    orig = _LAT_DH.llm_generate
    _LAT_DH.llm_generate = _by_text
    try:
        s._start_llm_prefetch("कुछ और")
        task = s._llm_prefetch[1]
        await _lat_asyncio.sleep(0.01)            # speculative request is in flight
        reply = await s._reason("दो लोग घायल हैं")
        await _lat_asyncio.sleep(0)
    finally:
        _LAT_DH.llm_generate = orig
    return (reply == "ठीक है।" and sent == ["कुछ और", "दो लोग घायल हैं"]
            and task.cancelled() and s._llm_prefetch is None)
check("#LATENCY a speculative request that is not byte-identical to the real round is discarded, never used",
      _lat_asyncio.run(_lat_prefetch_mismatch_not_used()))

async def _lat_prefetch_failure_retries():
    s = _lat_session()
    fake = _LatLLM([_LAT_LR.LLMReasoningError("HTTP 500"), _llm_result("जी।")])
    orig = _LAT_DH.llm_generate
    _LAT_DH.llm_generate = fake
    try:
        s._start_llm_prefetch("हाँ")
        reply = await s._reason("हाँ")
    finally:
        _LAT_DH.llm_generate = orig
    return reply == "जी।" and len(fake.calls) == 2 and s._turn_backend == "novita"
check("#LATENCY a failed speculative request falls through to the normal retry (same attempts/fallback chain)",
      _lat_asyncio.run(_lat_prefetch_failure_retries()))

async def _lat_no_prefetch_while_speaking_or_opening():
    s = _lat_session()
    calls = []
    async def _never(*a, **k):
        calls.append(1)
        return _llm_result("x")
    orig = _LAT_DH.llm_generate
    _LAT_DH.llm_generate = _never
    try:
        # transcript arrives while the caller is still speaking -> no speculative send
        s._stt = _LatFakeSTT([(0.0, {"kind": "speech_start"}),
                              (0.0, {"kind": "transcript", "text": "हेलो"}),
                              (0.0, {"kind": "speech_end"}),
                              (0.0, {"kind": "transcript", "text": "यहाँ एक्सीडेंट हुआ है"})])
        await s._collect_user_utterance()
        mid = len(calls)
        s._cancel_llm_prefetch()
        s._opening_line_pending = True
        s._start_llm_prefetch("x")
        opening = s._llm_prefetch is None
        s._opening_line_pending = False
        s._llm_http = None
        s._start_llm_prefetch("x")
        no_client = s._llm_http is None and s._llm_prefetch is None
        await _lat_asyncio.sleep(0)
    finally:
        _LAT_DH.llm_generate = orig
    return mid == 1 and opening and no_client
check("#LATENCY no speculative request mid-speech, on the scripted opening turn, or without the session client",
      _lat_asyncio.run(_lat_no_prefetch_while_speaking_or_opening()))

def _lat_ready_session(cls):
    s = cls.__new__(cls)
    cls.__init__(s, _FakeWS())
    s._accident_mode = True
    s.state.sub_type = "Car vs. Car Collision"
    s.state.category = "Vehicle Collisions"
    s.state.description = "Car collided with another car"
    s.state.vehicles_involved = 2
    s.state.casualties = 0
    s.state.location = {"lat": 26.140, "lng": 91.800, "label": "Guwahati"}
    s._opening_line_pending = False
    return s

async def _lat_submit_ack(cls):
    s = _lat_ready_session(cls)
    fake = _FakeLLM([_llm_result("", [("submit_incident", {})]), _llm_result("MODEL ACK")])
    orig = _LAT_DH.llm_generate
    _LAT_DH.llm_generate = fake
    try:
        reply = await s._reason("हाँ, भेज दीजिए")
    finally:
        _LAT_DH.llm_generate = orig
    last = s._history[-1]
    return s, fake.calls, reply, last.role == "model" and last.parts[0].text == reply

_s, _n, _r, _h = _lat_asyncio.run(_lat_submit_ack(HindiDispatcherSession))
check("#LATENCY Hindi: successful submit_incident -> fixed honest ack composed in code, one reasoning round, mirrored in history",
      _s.state.submitted and _n == 1 and _r == _LAT_DH._HINDI_SUBMIT_ACK and _h
      and "दर्ज" in _r and not any(w in _r for w in ("भेज दी गई", "रास्ते में", "मिनट")))
from severity_engine import dispatcher_english as _LAT_EN
_s, _n, _r, _h = _lat_asyncio.run(_lat_submit_ack(_LAT_EN.EnglishDispatcherSession))
check("#LATENCY English: post-submit ack is the English next_step script (registered / stay on the line, no dispatch or ETA claim)",
      _s.state.submitted and _n == 1 and _r == _LAT_EN._EN_SUBMIT_ACK and _h
      and "registered" in _r and not any(w in _r.lower() for w in ("dispatched", "on the way", "minutes", "goodbye")))
from severity_engine import dispatcher_assamese as _LAT_AS
_s, _n, _r, _h = _lat_asyncio.run(_lat_submit_ack(_LAT_AS.AssameseDispatcherSession))
check("#LATENCY Assamese keeps the model-written post-submit ack (behaviour unchanged: second round runs)",
      _s.state.submitted and _n == 2 and _r == "MODEL ACK")

async def _lat_failed_submit_not_acked():
    s = _lat_ready_session(HindiDispatcherSession)
    s.state.location = None          # submit is hard-gated -> fails
    fake = _FakeLLM([_llm_result("", [("submit_incident", {})]), _llm_result("लोकेशन बताइए")])
    orig = _LAT_DH.llm_generate
    _LAT_DH.llm_generate = fake
    try:
        reply = await s._reason("हाँ")
    finally:
        _LAT_DH.llm_generate = orig
    return not s.state.submitted and fake.calls == 2 and reply == "लोकेशन बताइए"
check("#LATENCY a REJECTED submit_incident never gets the 'registered' ack (model's normal second round handles it)",
      _lat_asyncio.run(_lat_failed_submit_not_acked()))

def _lat_token_caps():
    s = _lat_ready_session(HindiDispatcherSession)
    s._history = [_LAT_T.Content(role="user", parts=[_LAT_T.Part(text="नज़दीकी अस्पताल?")])]
    normal = s._round_max_tokens(False)
    s._history.append(_LAT_T.Content(role="user", parts=[_LAT_T.Part(function_response=_LAT_T.FunctionResponse(
        id="c1", name="find_nearest_facility", response={"ok": True}))]))
    helpline = s._round_max_tokens(False)
    s._history[-1] = _LAT_T.Content(role="user", parts=[_LAT_T.Part(function_response=_LAT_T.FunctionResponse(
        id="c1", name="update_form_field", response={"ok": True}))])
    accident = s._round_max_tokens(False)
    return (normal == _LAT_DH._MAX_OUTPUT_TOKENS and accident == _LAT_DH._MAX_OUTPUT_TOKENS
            and helpline >= 300 and s._round_max_tokens(True) == _LAT_DH._BRIEFING_MAX_OUTPUT_TOKENS)
check("#LATENCY reply after a helpline tool gets room for a full Hindi answer (was cut mid-word at 160); other turns keep the tight cap",
      _lat_token_caps())

_N = _LAT_DH._normalize_update_form_args
check("#LATENCY update_form_field arg drift {'casualties': '2'} -> field=casualties, number_value=2 (was a TypeError + up to 4 rounds)",
      _N({"casualties": "2"}) == {"field": "casualties", "number_value": 2}
      and _N({"vehiclesInvolved": 3}) == {"field": "vehiclesInvolved", "number_value": 3}
      and _N({"description": "Car hit a truck"}) == {"field": "description", "text_value": "Car hit a truck"})
check("#LATENCY arg drift is only mapped when unambiguous (well-formed / non-numeric / two keys / unknown keys untouched)",
      _N({"field": "casualties", "number_value": 2}) == {"field": "casualties", "number_value": 2}
      and _N({"casualties": "many"}) == {"casualties": "many"}
      and _N({"casualties": "2", "vehiclesInvolved": "2"}) == {"casualties": "2", "vehiclesInvolved": "2"}
      and _N({"casualties": "2", "foo": 1}) == {"casualties": "2", "foo": 1}
      and _N({"casualties": -1}) == {"casualties": -1} and _N({"casualties": True}) == {"casualties": True}
      and _N({"number_value": 2, "vehiclesInvolved": "2"}) == {"field": "vehiclesInvolved", "number_value": 2}
      and _N({"number_value": 3, "vehiclesInvolved": "2"}) == {"number_value": 3, "vehiclesInvolved": "2"})

async def _lat_drift_recorded():
    s = _lat_ready_session(HindiDispatcherSession)
    s.state.casualties = None
    res = await s._dispatch_tool("update_form_field", {"casualties": "2"})
    return res.get("ok") is True and s.state.casualties == 2
check("#LATENCY drifted update_form_field call is actually recorded in the form (no failed tool round)",
      _lat_asyncio.run(_lat_drift_recorded()))
# ── end voice latency section ──────────────────────────────────────────────────

# ── #SAARAS account-level close (credits exhausted) → one "failed", no reconnect storm ──
from severity_engine import sarvam_speech as _ss
class _ClosingWS:
    def __aiter__(self): return self
    async def __anext__(self):
        raise Exception("received 1003 (unsupported data) Credits exhausted. Add credits in the API Dashboard.")
async def _saaras_credit_case():
    st = _ss.SaarasStream("hi-IN")
    st._connected_at = __import__("time").monotonic()
    ws = _ClosingWS(); st._ws = ws
    await st._reader(ws)
    ev = await st.get_event(timeout=0.2)
    connects = []
    async def _no_connect(): connects.append(1)
    st.connect = _no_connect
    await st.send_audio(b"\x00\x00" * 160)
    return ev, connects, st._ws
_ev_s, _conn_s, _ws_s = asyncio.run(_saaras_credit_case())
check("#SAARAS 'Credits exhausted' close → one failed event (caller is told), reconnects paused",
      _ev_s and _ev_s.get("kind") == "failed" and _conn_s == [] and _ws_s is None)

print("\nALL TESTS PASSED")
