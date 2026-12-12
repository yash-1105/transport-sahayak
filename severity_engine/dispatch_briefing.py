"""
dispatch_briefing.py — the post-submission closing sequence shared by BOTH
voice dispatchers (English / Hindi / Assamese, all on the shared
Saaras→Novita→Bulbul pipeline in dispatcher_hindi.py since the 2026-12
self-hosted migration) and the text chat (channel="chat").

After submit_incident, the browser dashboard runs its EXISTING matching flow
(MatchingPanel.tsx: registry responders + road-network routing + the ambulance/fire/towing station
ETA cards) and sends the same numbers it is already displaying back over the
dispatcher WebSocket as one {"type": "dispatch_update", "services": {...}}
frame. Nothing in this module computes an ETA — it only turns those
already-displayed values, plus the incident conditions already collected in
DispatcherState, into ONE final synthetic model turn: responder ETAs → SOP
safety guidance → follow-up-call script → goodbye.

Honesty rules (CLAUDE.md hard rules — do not weaken when editing):
  - Every time is spoken as an ESTIMATE ("estimated arrival, approximately N
    minutes"), matching the dashboard's own "Calculated estimate — not live
    tracking" cards. Never phrased as tracked fact.
  - Services are said to be NOTIFIED / responding-from, never "dispatched and
    being tracked" — the dispatch record is a notification record only, and
    the system tracks no vehicle.
  - The model is instructed to use these exact names and numbers verbatim and
    never to invent or adjust one.
"""
from typing import Optional

# ── SOP safety guidance ────────────────────────────────────────────────────────
# Deterministic mapping from the flags already collected in DispatcherState to
# fixed, vetted first-response instructions — the model chooses HOW to say
# them naturally, never WHICH apply (same rule-first pattern as next_question).
# Ordered life-threat first; at most _MAX_SPECIFIC_SOPS specific instructions
# are given plus the general one, so a caller is never read a long checklist.

_MAX_SPECIFIC_SOPS = 3

_SOPS = [
    {
        "key": "bleeding",
        "applies": lambda st: "Heavy bleeding" in st.flags,
        "en": "If someone is bleeding heavily, apply firm pressure using a clean cloth, and do not remove the cloth once pressure has been applied.",
        "hi": "यदि किसी व्यक्ति को बहुत अधिक खून बह रहा है, तो साफ कपड़े से लगातार दबाव बनाए रखें। कपड़ा बार-बार न हटाएँ।",
        # ⚠ ASSAMESE (as-IN) — machine-authored, PENDING NATIVE REVIEW (see the
        # as-IN authoring note near build_briefing_instruction). Additive: adding
        # this key never changes the "en"/"hi" values or their code paths.
        "as": "যদি কোনোবাৰ বেছি তেজ ওলাই আছে, তেন্তে এখন পৰিষ্কাৰ কাপোৰেৰে জোৰেৰে হেঁচি ধৰক, আৰু হেঁচা দিয়াৰ পিছত কাপোৰখন নাতৰাব।",
    },
    {
        "key": "fire",
        "applies": lambda st: "Fire" in st.flags,
        "en": "Move everyone away from the vehicle immediately, and do not attempt to extinguish a large fire yourselves.",
        "hi": "सभी लोगों को वाहन से तुरंत सुरक्षित दूरी पर ले जाएँ। यदि आग बड़ी है तो उसे खुद बुझाने का प्रयास न करें।",
        "as": "সকলোকে তৎক্ষণাৎ গাড়ীৰ পৰা আঁতৰাই নিৰাপদ দূৰত্বলৈ লৈ যাওক, আৰু ডাঙৰ জুই নিজে নুমুৱাবলৈ চেষ্টা নকৰিব।",
    },
    {
        # Covers both "confirmed unconscious" and "not breathing normally" —
        # flag polarity: Conscious/Breathing in flags_discussed but NOT in
        # flags means the caller confirmed the bad state (see
        # dispatcher_live._tool_update_form_field).
        "key": "unconscious",
        "applies": lambda st: (
            ("Conscious" in st.flags_discussed and "Conscious" not in st.flags)
            or ("Breathing" in st.flags_discussed and "Breathing" not in st.flags)
        ),
        "en": "Do not move the injured person unless there is immediate danger such as fire, and keep their head and neck as still as possible.",
        "hi": "यदि तत्काल खतरा न हो, तो घायल व्यक्ति को बिल्कुल न हिलाएँ, और उसके सिर और गर्दन को जितना हो सके स्थिर रखें।",
        "as": "তৎক্ষণাৎ বিপদ (যেনে জুই) নাথাকিলে আহত ব্যক্তিজনক নলৰাব, আৰু তেওঁৰ মূৰ আৰু ডিঙি যিমান পাৰি স্থিৰ কৰি ৰাখক।",
    },
    {
        "key": "trapped",
        "applies": lambda st: "Trapped" in st.flags,
        "en": "Do not try to force open crushed doors or pull a trapped person out unless there is an immediate threat.",
        "hi": "यदि तत्काल खतरा न हो, तो फँसे हुए व्यक्ति को जबरन बाहर निकालने या दबे दरवाज़े ज़बरदस्ती खोलने का प्रयास न करें।",
        "as": "তৎক্ষণাৎ বিপদ নাথাকিলে আটক হৈ থকা ব্যক্তিজনক বলেৰে বাহিৰলৈ উলিয়াবলৈ বা লেপেটা দুৱাৰ জোৰকৈ খুলিবলৈ চেষ্টা নকৰিব।",
    },
    {
        "key": "hazmat",
        "applies": lambda st: "Hazardous material" in st.flags,
        "en": "Keep everyone well away from any spilled fuel or chemicals, and do not touch or go near the material.",
        "hi": "गिरे हुए ईंधन या केमिकल से सभी लोगों को दूर रखें, और उसे छूने या उसके पास जाने की कोशिश न करें।",
        "as": "পৰি যোৱা ইন্ধন বা ৰাসায়নিক পদাৰ্থৰ পৰা সকলোকে আঁতৰত ৰাখক, আৰু সেয়া চুবলৈ বা ওচৰলৈ যাবলৈ চেষ্টা নকৰিব।",
    },
]

_GENERAL_SOP = {
    "key": "general",
    "en": "Please stay calm, and keep everyone at a safe distance from moving traffic. The emergency services have been notified.",
    "hi": "कृपया शांत रहें। सभी लोगों को यातायात से सुरक्षित दूरी पर रखें। आपातकालीन सेवाओं को सूचित कर दिया गया है।",
    "as": "অনুগ্ৰহ কৰি শান্ত থাকক। সকলোকে চলাচল কৰা যান-বাহনৰ পৰা নিৰাপদ দূৰত্বত ৰাখক। জৰুৰীকালীন সেৱাসমূহক খবৰ দিয়া হৈছে।",
}


def select_sops(state) -> list:
    """The SOP instructions applicable to this incident, life-threat first,
    capped so the caller is never overwhelmed. Always ends with the general
    stay-calm/stay-clear-of-traffic instruction."""
    chosen = [s for s in _SOPS if s["applies"](state)][:_MAX_SPECIFIC_SOPS]
    chosen.append(_GENERAL_SOP)
    return chosen


# ── Hindi number rendering ─────────────────────────────────────────────────────
# Bulbul reads bare digits unreliably mid-sentence (same reason the opening
# line spells out 1033 — see dispatcher_hindi.py), so ETA minutes are handed
# to the model already rendered as Hindi words. Hindi numbers 1–99 are
# irregular, so a full table is the standard approach.

_HINDI_NUMBERS = (
    "शून्य एक दो तीन चार पाँच छह सात आठ नौ दस "
    "ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस बीस "
    "इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस उनतीस तीस "
    "इकतीस बत्तीस तैंतीस चौंतीस पैंतीस छत्तीस सैंतीस अड़तीस उनतालीस चालीस "
    "इकतालीस बयालीस तैंतालीस चवालीस पैंतालीस छियालीस सैंतालीस अड़तालीस उनचास पचास "
    "इक्यावन बावन तिरपन चौवन पचपन छप्पन सत्तावन अट्ठावन उनसठ साठ "
    "इकसठ बासठ तिरसठ चौंसठ पैंसठ छियासठ सड़सठ अड़सठ उनहत्तर सत्तर "
    "इकहत्तर बहत्तर तिहत्तर चौहत्तर पचहत्तर छिहत्तर सतहत्तर अठहत्तर उनासी अस्सी "
    "इक्यासी बयासी तिरासी चौरासी पचासी छियासी सत्तासी अट्ठासी नवासी नब्बे "
    "इक्यानवे बानवे तिरानवे चौरानवे पंचानवे छियानवे सत्तानवे अट्ठानवे निन्यानवे सौ"
).split()


def hindi_minutes(minutes: int) -> str:
    """ETA minutes as spoken Hindi, e.g. 26 -> "छब्बीस मिनट"."""
    minutes = max(1, int(round(minutes)))
    if minutes <= 100:
        return f"{_HINDI_NUMBERS[minutes]} मिनट"
    hours = minutes // 60
    return f"{_HINDI_NUMBERS[hours]} घंटे से ज़्यादा"


# ── Responder lines from the dashboard's dispatch_update payload ──────────────

def _facility_location(name: str) -> str:
    """Station names in the seed data follow "<Facility label> — <Location>"
    (e.g. "108 Post — Khanapara") — same convention MatchingPanel's own ETA cards
    use: what matters to the caller is the location, not the internal label."""
    idx = (name or "").find("—")
    return name[idx + 1:].strip() if idx >= 0 else (name or "").strip()


def _service(services: Optional[dict], key: str) -> Optional[dict]:
    entry = (services or {}).get(key)
    if not entry or not entry.get("name"):
        return None
    return entry


def _eta_min(entry: dict) -> Optional[int]:
    eta = entry.get("etaMinutes")
    if eta is None:
        return None
    try:
        return max(1, int(round(float(eta))))
    except (TypeError, ValueError):
        return None


def _responder_facts_en(services: Optional[dict]) -> list:
    """One fact line per responder section -- ambulance, fire, towing,
    nearest trauma centre, nearest police station -- ALWAYS, in that exact
    order, five lines every single time regardless of what data arrived.

    Real reported bug: a service missing from the dispatch_update payload
    (matching failed for just that one service, or it genuinely wasn't
    relevant) used to silently OMIT that entire section from the briefing
    -- the caller never heard anything about it at all, not even that it
    was unavailable. Every section is now mandatory: if a service's data
    is missing, its line explicitly says so ("currently unavailable")
    instead of vanishing. This also means the returned list is never empty
    or partial, so callers (english_briefing.py) no longer need an
    "if no facts at all" fallback branch."""
    # ETA phrasing simplified (2026-07): the responder lines state just the
    # estimated arrival time, no longer the "responds from {location}" ORIGIN
    # facility -- the origin was internal detail the caller doesn't act on, and
    # it made every line longer. Hospital/police below still NAME their facility
    # because that names the DESTINATION (the trauma centre the caller may head
    # to, the station that was notified), not an origin the responder comes from.
    facts = []
    amb = _service(services, "ambulance")
    if amb:
        eta = _eta_min(amb)
        facts.append(
            "The nearest ambulance service has been notified"
            + (f" — estimated arrival in approximately {eta} minutes." if eta else ".")
        )
    else:
        facts.append("Ambulance dispatch details are currently unavailable.")

    fire = _service(services, "fire")
    if fire:
        eta = _eta_min(fire)
        facts.append(
            "The fire service has been notified"
            + (f" — estimated arrival in approximately {eta} minutes." if eta else ".")
        )
    else:
        facts.append("Fire service dispatch details are currently unavailable.")

    tow = _service(services, "towing")
    if tow:
        eta = _eta_min(tow)
        facts.append(
            "A towing and recovery service has been notified"
            + (f" — estimated arrival in approximately {eta} minutes." if eta else ".")
        )
    else:
        facts.append("Towing and recovery service dispatch details are currently unavailable.")

    hos = _service(services, "hospital")
    if hos:
        eta = _eta_min(hos)
        facts.append(
            f"The nearest trauma centre is {hos['name']}"
            + (f", an estimated {eta} minutes away by road." if eta else ".")
        )
    else:
        facts.append("Details of the nearest trauma centre are currently unavailable.")

    pol = _service(services, "police")
    if pol:
        eta = _eta_min(pol)
        facts.append(
            f"The nearest police station, {pol['name']}, has also been notified"
            + (f" — an estimated {eta} minutes away." if eta else ".")
        )
    else:
        facts.append("Details of the nearest police station are currently unavailable.")

    return facts


def _responder_facts_hi(services: Optional[dict]) -> list:
    # ETA phrasing simplified (2026-07) -- same change as _responder_facts_en:
    # each responder line now states just the estimated time, not the
    # "{location} से आएगी" origin. Hospital/police still name their facility
    # (the destination/notified station), not an origin.
    facts = []
    amb = _service(services, "ambulance")
    if amb:
        eta = _eta_min(amb)
        facts.append(
            "एम्बुलेंस सेवा को सूचित कर दिया गया है"
            + (f" — अनुमानित समय लगभग {hindi_minutes(eta)}।" if eta else "।")
        )
    fire = _service(services, "fire")
    if fire:
        eta = _eta_min(fire)
        facts.append(
            "फायर ब्रिगेड को सूचित कर दिया गया है"
            + (f" — अनुमानित समय लगभग {hindi_minutes(eta)}।" if eta else "।")
        )
    tow = _service(services, "towing")
    if tow:
        eta = _eta_min(tow)
        facts.append(
            "टो करने वाली गाड़ी (रिकवरी सेवा) को सूचित कर दिया गया है"
            + (f" — अनुमानित समय लगभग {hindi_minutes(eta)}।" if eta else "।")
        )
    hos = _service(services, "hospital")
    if hos:
        eta = _eta_min(hos)
        facts.append(
            f"सबसे नज़दीकी उपयुक्त अस्पताल {hos['name']} है"
            + (f" — सड़क से अनुमानित लगभग {hindi_minutes(eta)} की दूरी पर।" if eta else "।")
        )
    pol = _service(services, "police")
    if pol:
        eta = _eta_min(pol)
        facts.append(
            f"सबसे नज़दीकी पुलिस थाने ({pol['name']}) को भी सूचित कर दिया गया है"
            + (f" — अनुमानित लगभग {hindi_minutes(eta)} की दूरी पर।" if eta else "।")
        )
    return facts


# ⚠⚠ ASSAMESE (as-IN) CONTENT — MACHINE-AUTHORED, PENDING NATIVE REVIEW ⚠⚠
# Everything below tagged `as` / `_as` / `_AS` was authored without a native
# Assamese (অসমীয়া) reviewer in the loop. It is grammatically plausible and
# built to the same honesty rules as the hi/en paths, but MUST be proofread by a
# native speaker before any real deployment. Unlike Hindi's pre-rendered number
# words (which exist ONLY because Sarvam Bulbul misreads bare digits), Assamese
# ETA minutes are left as digits in the instruction and the reasoning model is
# told to speak them AS ASSAMESE WORDS (see the as-IN lang_note) — the same
# approach English already uses, so no error-prone hand-written Assamese number
# table is introduced here. The as-IN TTS (Bulbul as-IN) receives only
# the model's Assamese-word output, never a bare digit.
def _responder_facts_as(services: Optional[dict]) -> list:
    facts = []
    amb = _service(services, "ambulance")
    if amb:
        eta = _eta_min(amb)
        facts.append(
            "এম্বুলেন্স সেৱাক জনোৱা হৈছে"
            + (f" — আনুমানিক সময় প্ৰায় {eta} মিনিট।" if eta else "।")
        )
    fire = _service(services, "fire")
    if fire:
        eta = _eta_min(fire)
        facts.append(
            "দমকল বাহিনীক জনোৱা হৈছে"
            + (f" — আনুমানিক সময় প্ৰায় {eta} মিনিট।" if eta else "।")
        )
    tow = _service(services, "towing")
    if tow:
        eta = _eta_min(tow)
        facts.append(
            "টো কৰা গাড়ী (উদ্ধাৰ সেৱা)ক জনোৱা হৈছে"
            + (f" — আনুমানিক সময় প্ৰায় {eta} মিনিট।" if eta else "।")
        )
    hos = _service(services, "hospital")
    if hos:
        eta = _eta_min(hos)
        facts.append(
            f"আটাইতকৈ ওচৰৰ উপযুক্ত চিকিৎসালয় হৈছে {hos['name']}"
            + (f" — পথেৰে আনুমানিক প্ৰায় {eta} মিনিটৰ দূৰত্বত।" if eta else "।")
        )
    pol = _service(services, "police")
    if pol:
        eta = _eta_min(pol)
        facts.append(
            f"আটাইতকৈ ওচৰৰ আৰক্ষী থানা ({pol['name']})কো জনোৱা হৈছে"
            + (f" — আনুমানিক প্ৰায় {eta} মিনিটৰ দূৰত্বত।" if eta else "।")
        )
    return facts


# ── Closing script (follow-up call information) ────────────────────────────────
# _CLOSING_EN is used ONLY by english_briefing.py (confirmed: no Hindi code
# path ever passes language_code != "hi-IN" to build_briefing_instruction),
# so restructuring it here cannot affect Hindi -- _CLOSING_HI, directly
# below, is untouched. Trimmed from an earlier 6-line form: the leading
# "your incident has been registered" / "all teams informed" lines were
# redundant with (a) the dedicated opening confirmation sentence
# english_briefing.py's prompt now explicitly asks for, and (b) the five
# individual per-service notification facts (_responder_facts_en) that
# already say each service was notified — and they placed "you may now
# disconnect" BEFORE the follow-up-call/callback instructions, which reads
# backwards (telling the caller to hang up, then continuing to talk).
_CLOSING_EN = [
    "Our team will contact you within the next two hours to confirm that help has reached you and to check on the situation.",
    "If for any reason you do not receive that follow-up call, please call this helpline again after emergency services have arrived, or after a few hours, so that we can close the incident.",
    "You may now safely disconnect this call. Take care, and we hope everyone remains safe.",
]

# Trimmed to match _CLOSING_EN's fixed 3-line form (Hindi was never updated).
# Removed the two leading lines — "आपकी घटना सफलतापूर्वक दर्ज कर ली गई है।"
# (the incident-registered confirmation, which the post-submit ACK the model
# already speaks says — this was the "submitted twice" bug) and "सभी आवश्यक
# आपातकालीन सेवाओं को सूचित कर दिया गया है।" (already covered by the five
# per-service responder facts) — and moved "अब आप यह कॉल समाप्त कर सकते हैं"
# to the END, after the follow-up/callback instructions (it read backwards
# before). Content/honesty otherwise unchanged.
_CLOSING_HI = [
    "अगले दो घंटों के भीतर हमारी टीम आपसे दोबारा संपर्क करेगी, ताकि यह पुष्टि की जा सके कि सहायता आपके पास पहुँच गई है और स्थिति कैसी है।",
    "यदि किसी कारणवश आपको यह फ़ॉलो-अप कॉल न मिले, तो कृपया सहायता पहुँचने के बाद, या कुछ घंटों बाद, इस हेल्पलाइन पर दोबारा कॉल करें, ताकि हम घटना को बंद कर सकें।",
    "अब आप यह कॉल सुरक्षित रूप से समाप्त कर सकते हैं। अपना ध्यान रखिए... हमें उम्मीद है कि सभी सुरक्षित रहेंगे।",
]

# TEXT-CHAT closing (English) — chat-appropriate wording, used ONLY by the chat
# dispatcher (dispatcher_chat.py). Deliberately contains NO voice phrasing: no
# "call", "line", "stay on the line", or "disconnect" anywhere. The voice
# constants (_CLOSING_EN / _CLOSING_HI / _CLOSING_AS) are untouched.
_CLOSING_CHAT = [
    "Our team will follow up within the next two hours to confirm that help has reached you and to check on the situation.",
    "If you need anything else, just send another message here.",
    "Your report has been filed — take care, and stay safe.",
]

# ⚠ ASSAMESE (as-IN) — machine-authored, PENDING NATIVE REVIEW. Mirrors the
# fixed 3-line form of _CLOSING_HI / _CLOSING_EN (two-hour follow-up →
# call-back-if-missed → polite close). Used ONLY by the as-IN briefing path.
_CLOSING_AS = [
    "অহা দুই ঘণ্টাৰ ভিতৰত আমাৰ দলটোৱে আপোনাৰ সৈতে পুনৰ যোগাযোগ কৰিব, যাতে সহায় আপোনাৰ ওচৰ পাইছে নে নাই আৰু পৰিস্থিতি কেনে সেয়া নিশ্চিত কৰিব পাৰি।",
    "যদি কোনো কাৰণত আপুনি এই ফলো-আপ কলটো নাপায়, তেন্তে অনুগ্ৰহ কৰি সহায় পোৱাৰ পিছত, বা কেইঘণ্টামানৰ পিছত, এই হেল্পলাইনলৈ পুনৰ কল কৰিব, যাতে আমি ঘটনাটো বন্ধ কৰিব পাৰোঁ।",
    "এতিয়া আপুনি এই কলটো নিৰাপদে সমাপ্ত কৰিব পাৰে। নিজৰ যত্ন লওক... আমি আশা কৰোঁ সকলো নিৰাপদে থাকিব।",
]


# ── Historical note (superseded 2026-12) ──────────────────────────────────────
# Since the 2026-12 self-hosted migration English voice delivers its briefing
# through build_briefing_instruction (below) exactly like Hindi — the Gemini
# Live / Gemini Flash / Google TTS mechanisms described next were deleted.
# History: build_unified_briefing (and, before it, build_briefing_segments)
# used to build the text handed to Gemini LIVE as a synthetic turn -- see
# CLAUDE.md's Rounds 1-5 for the full saga of native-audio generation-length
# and session-lifecycle issues that caused. That entire delivery mechanism has
# been replaced: Gemini Live's job now ends at "your report has been submitted
# successfully" (dispatcher_live.py's _end_conversation_and_deliver_briefing),
# and the closing briefing is generated as plain text by Gemini Flash
# (english_briefing.py's generate_dispatch_script — a single batch
# generate_content call, not a live audio turn) and spoken by Google Cloud
# Text-to-Speech, not Gemini Live's own audio. english_briefing.py reuses the
# SAME deterministic facts/SOPs/closing helpers below (_responder_facts_en,
# select_sops, _CLOSING_EN) that this function used to assemble into a
# Gemini-Live-turn-shaped instruction string -- only the delivery mechanism
# changed, not the underlying content or its sourcing.
# Hindi (build_briefing_instruction, directly below) is completely unaffected.


# ── TEXT-CHAT closing (English only) ─────────────────────────────────────────

def _build_chat_briefing_instruction(state) -> str:
    """The chat closing instruction: responder ETAs are rendered as separate
    countdown CARDS by the frontend, so this text must NOT list arrival times —
    it briefly confirms the report is filed + which services were notified,
    gives the SOP safety guidance, and closes with the chat-appropriate
    _CLOSING_CHAT lines. Chat wording only — never "call"/"line"/"disconnect"."""
    sops = select_sops(state)
    sop_lines = [s["en"] for s in sops]
    return (
        "(SYSTEM UPDATE — not the user speaking. The report was submitted and the response "
        "dashboard has matched the responding services. This is the closing summary of the report "
        "(the chat then stays open for any follow-up questions). The responder names and their "
        "estimated arrival times are shown to the user as "
        "separate cards right here in the chat, so do NOT restate any arrival time, minutes, "
        "distance, or facility name in your text — the cards already show them. Write ONE warm, "
        "brief closing chat MESSAGE (this is a typed chat, never a phone call — never say \"call\", "
        "\"line\", \"stay on the line\", or \"disconnect\"). Include, in this order:\n"
        "1. One short sentence confirming the report has been filed and that the nearest emergency "
        "services have been notified and are being arranged right now (services NOTIFIED — never "
        "\"dispatched and tracked\", and NO times/numbers).\n"
        "2. SAFETY INSTRUCTIONS for the caller to follow now — give exactly these, briefly, in order:\n"
        + "\n".join(f"   - {line}" for line in sop_lines)
        + "\n3. CLOSING — finish with these points, in order:\n"
        + "\n".join(f"   - {line}" for line in _CLOSING_CHAT)
        + "\n\nDo not ask the user a question and do not call any tool in THIS closing message. "
        "Do NOT end the chat or say a final goodbye — after this, the chat stays open and you keep "
        "helping if the user asks anything else.)"
    )


# ── The single combined turn (Hindi only) ───────────────────────────────────

def build_briefing_instruction(state, services: Optional[dict], language_code: str, channel: str = "voice") -> str:
    """One synthetic model turn (same parenthesized-system-note convention as
    the kickoff/reconnect turns) that carries everything the agent must
    deliver before the call ends. `services` is the browser's dispatch_update
    payload — the exact values the dashboard is displaying — or None if it
    never arrived (the ETA section is then skipped honestly, never invented).

    channel="voice" (default) is the UNCHANGED voice path. channel="chat"
    (English text chat only) returns a TEXT-appropriate instruction: the
    responder ETAs are shown to the user as separate countdown CARDS, so the
    text must NOT restate arrival times; and it uses chat wording with the
    _CLOSING_CHAT lines (no "call"/"line"/"disconnect")."""
    if channel == "chat":
        return _build_chat_briefing_instruction(state)
    hindi = language_code == "hi-IN"
    assamese = language_code == "as-IN"
    sops = select_sops(state)
    if assamese:
        # as-IN branch (additive) — never reached for hi-IN/en-IN, so those two
        # paths run the exact original expressions in the else below, unchanged.
        facts = _responder_facts_as(services)
        sop_lines = [s.get("as", s["en"]) for s in sops]
        closing = _CLOSING_AS
    else:
        facts = _responder_facts_hi(services) if hindi else _responder_facts_en(services)
        sop_lines = [s["hi"] if hindi else s["en"] for s in sops]
        closing = _CLOSING_HI if hindi else _CLOSING_EN

    if facts:
        facts_block = (
            "1. RESPONDING SERVICES — announce these to the caller. Use these exact names and "
            "numbers, word for word — NEVER invent, round differently, or change any time or name. "
            "Every time is an estimate and must sound like one (\"estimated\", \"approximately\" / "
            "\"अनुमानित\", \"लगभग\"):\n"
            + "\n".join(f"   - {f}" for f in facts)
        )
    else:
        facts_block = (
            "1. RESPONDING SERVICES — no estimated times are available right now. Simply tell the "
            "caller the emergency services have been notified and are being arranged. Do NOT invent "
            "any arrival time, facility name, or number."
        )

    if assamese:
        # as-IN lang_note (additive) — reasoning model delivers in spoken
        # Assamese; numbers spelled as Assamese words so eleven_v3 never voices a
        # bare digit. ⚠ machine-authored, pending native review.
        lang_note = (
            "Speak in simple, natural spoken Assamese (অসমীয়া) as before (the material below is "
            "already in Assamese — deliver it faithfully; any facility or hospital name written in "
            "English letters must be spoken with natural Assamese pronunciation). Write EVERY number "
            "as an Assamese word, never as bare digits (e.g. 20 → \"বিশ\"). "
            "অতি সংক্ষিপ্ত হওক — এইটো এটা ফোন কল আৰু কলাৰজন জৰুৰী অৱস্থাত আছে। প্ৰতিটো সেৱা, প্ৰতিটো "
            "সুৰক্ষা-নিৰ্দেশ আৰু সামৰণিৰ প্ৰতিটো কথা কেৱল এটা চুটি খণ্ডবাক্যত কওক — কোনো পুনৰাবৃত্তি নাই, "
            "কোনো ভূমিকা নাই, কোনো অতিৰিক্ত শব্দ নাই। য'ত স্বাভাৱিক, তাত দুটা সেৱা এটা চুটি বাক্যতে "
            "সংযুক্ত কৰক। গোটেই কথাখিনি দ্ৰুতভাৱে, আন্তৰিকতাৰে, কিন্তু অতি কম শব্দত সম্পূৰ্ণ কৰক। "
        )
    else:
        lang_note = (
            "Speak in simple, natural spoken Hindi as before (the material below is already in Hindi — "
            "deliver it faithfully; any facility or hospital name written in English letters must be "
            "spoken with natural Hindi pronunciation, and numbers are already written out as words). "
            # Phone-call brevity: a live call's briefing ran ~56s of audio -- far too long
            # for a caller in an emergency. Keep every part to ONE short clause; the caller
            # needs the facts fast, not a padded speech. (Hindi-only path.)
            "बहुत संक्षिप्त रहें — यह फ़ोन कॉल है और caller आपात स्थिति में है। हर सेवा, हर सुरक्षा-निर्देश और "
            "समापन की हर बात को सिर्फ़ एक छोटे वाक्यांश में कहें — कोई दोहराव नहीं, कोई भूमिका नहीं, कोई "
            "अतिरिक्त शब्द नहीं। जहाँ स्वाभाविक हो, दो सेवाओं को एक ही छोटे वाक्य में जोड़ दें। पूरी बात तेज़ी "
            "से, गर्मजोशी से, पर बहुत कम शब्दों में पूरी करें। "
            if hindi
            else (
                "Speak in natural, warm, simple spoken Indian English as before (your words are read "
                "aloud by text-to-speech: no lists, no markdown). "
                # Same phone-call brevity rule as the Hindi branch (English voice
                # now shares the Sarvam pipeline -- self-hosted migration 2026-12).
                "Be very brief -- this is a phone call and the caller is in an emergency. Say each "
                "service, each safety instruction and each closing point in ONE short clause -- no "
                "repetition, no preamble, no extra words; join two services in one short sentence "
                "where natural. "
            )
        )

    return (
        "(SYSTEM UPDATE — not the caller speaking. The incident report was submitted successfully "
        "and the response dashboard has now matched the responding services. This is your FINAL "
        "turn of the call. "
        + lang_note
        + "Deliver ALL of the following as one continuous, natural, conversational reply — a "
        "caring human operator wrapping up an emergency call, never a robot reading a checklist. "
        "Use brief natural connectors between parts, and keep the pace calm:\n\n"
        + facts_block
        + "\n\n2. SAFETY INSTRUCTIONS for the caller to follow now — give exactly these, briefly and "
        "clearly, in this order:\n"
        + "\n".join(f"   - {line}" for line in sop_lines)
        + "\n\n3. CLOSING — finish the call with all of these points, in this order:\n"
        + "\n".join(f"   - {line}" for line in closing)
        + "\n\nDo not ask the caller any further question, do not call any tool, and after this "
        "reply say nothing more — the call ends here.)"
    )
