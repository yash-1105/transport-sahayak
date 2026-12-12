"""
dispatcher_live.py — the SHARED dispatcher core: DispatcherSession (state,
tools, deterministic sequencing) used by every conversational dispatcher.

History: this module used to also run the English voicebot on Gemini Live
(Vertex AI native audio). The self-hosted migration (2026-12) removed every
Google dependency; the English voicebot now runs on the shared Sarvam STT ->
Novita -> Sarvam TTS pipeline (dispatcher_english.py, a subclass of
dispatcher_hindi.HindiDispatcherSession). The Gemini Live session runtime
(connect/config, reconnect watchdog, audio pumps, Flash+Google-TTS briefing)
was deleted here; what remains is the provider-neutral core every pipeline
(voice hi/en/as, Exotel phone calls, /ws/chat) inherits:

  - DispatcherState and the REQUIRED_FIELDS sequencing groups;
  - the shared tool declarations (_TOOL_DECLARATIONS) and their handlers:
    search_incident_type (with the deterministic vehicle-pair and same-type
    overrides), search_incident_categories, update_form_field (taxonomy
    re-validation), get_current_location, submit_incident (hard-gated on
    required fields in plain Python, never model judgment);
  - _compute_still_missing / next_question, tone_reminder, fast_track;
  - the rule-first transcript backstop (_apply_local_signals_from_transcript);
  - the serialized WebSocket writers and keep-alive.

The model is never trusted to invent an incident type or to submit without
confirmation -- matches this project's rule-first architecture (see
severity_engine/dispatch.py, local_extract.py for the same pattern).
"""
import asyncio
import json
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from typing import Optional

from fastapi import WebSocket

from . import classifier, local_extract

logger = logging.getLogger("dispatcher_live")

SUPPORTED_LANGUAGES = ("en-IN", "hi-IN")
_DEFAULT_LANGUAGE = "en-IN"

_LOCATION_TIMEOUT_S = 8.0

# Real reported bug (predates the 2026-07 Gemini-Flash+TTS redesign below):
# the call would sometimes go silent mid-briefing with no error shown at all
# -- not a spoken cutoff, a hard connection drop. Root cause: this WebSocket
# had NO application-level keepalive of any kind, and the post-submission
# phase can legitimately have multi-second stretches with zero bytes on the
# wire in either direction -- waiting on the browser's dispatch_update (up to
# DISPATCH_BRIEFING_WAIT_S), and, now, while Gemini Flash generates the
# script and Google Cloud TTS synthesizes it (nothing streams during that
# latency either). If Railway (or any proxy between it and the browser) has
# an idle-connection timeout, a long enough silent gap gets the socket closed
# out from under the call -- which the frontend's ws.onclose handler treats,
# once submitted=True, as a normal call end (no reconnect, no error; see
# submittedRef in useVoiceDispatcher.ts) -- i.e. exactly "the agent just
# stops talking" with nothing on screen to explain why. Fixed with a
# periodic lightweight JSON frame sent for the WHOLE call (not just
# post-submission -- normal conversational pauses can be silent too), often
# enough that no idle gap this call can ever produce gets close to a
# plausible proxy timeout. The frontend already safely no-ops any
# unrecognized event type (see the `default` case in handleServerEvent),
# so this needed no frontend change to be effective.
_KEEPALIVE_INTERVAL_S = float(os.environ.get("DISPATCHER_KEEPALIVE_INTERVAL_S", "10"))

# ── Post-submission closing briefing ─────────────────────────────────────────
# After submit_incident the browser dashboard runs its existing matching flow
# and sends the SAME responder ETAs it displays back as one "dispatch_update"
# frame. How long to wait for that frame before closing without ETAs (the
# matching flow normally takes ~5-10s; a duplicate-confirmation dialog can
# stall it, hence the generous but finite window).
_DISPATCH_WAIT_S = float(os.environ.get("DISPATCH_BRIEFING_WAIT_S", "30"))

_RECONNECT_APOLOGY = {
    "hi-IN": "मुझे क्षमा कीजिए, तकनीकी समस्या आ गई है। कृपया दोबारा बोलें।",
    "en-IN": "I'm sorry, there was a brief technical problem. Could you please say that again?",
}

# ── Vehicle-pair matching (Issue: "कार की ट्रक से टक्कर" -> Car vs. Car) ──────
# The keyword classifier's "Car vs. Car Collision" record has keyword-stuffed
# cause text ("car to car crash / another car / car hit car ...") that
# out-scores "Truck vs. Car – Speed Differential" even when the caller
# explicitly named both a car AND a truck -- reproduced directly:
# classifier.guess("car collided with a truck") -> Car vs. Car Collision.
# Deterministic fix at the dispatcher-tool level: when the caller's own words
# name two distinct vehicle types, the recorded subType must name both.
# Devanagari aliases are matched as EXACT whole tokens (never substrings) so
# "सरकार" can never match "कार", and English aliases with word boundaries so
# "cargo" can never match "car".
# The `say` aliases in Bengali-Assamese script (কাৰ/ট্ৰাক/বাছ/…) are the as-IN
# additions (⚠ machine-authored, pending native review). They are ADDITIVE: an
# alias is matched only as an exact WHOLE TOKEN (never a substring), and Bengali
# script is disjoint from both Devanagari and Latin, so a Bengali alias can never
# appear in a Hindi or English caller's token set — Hindi/English vehicle
# detection is provably unchanged (regression-tested in tests.py).
_VEHICLE_TYPES: dict[str, dict] = {
    "car": {"say": ["car", "कार", "गाड़ी", "কাৰ", "গাড়ী", "গাড়ি", "বাহন"], "subtype": [r"\bcar\b"]},
    "truck": {"say": ["truck", "lorry", "ट्रक", "लॉरी", "ट्राला", "ট্ৰাক", "ট্রাক", "লৰী"], "subtype": [r"\btruck\b"]},
    "bus": {"say": ["bus", "बस", "বাছ", "বাস"], "subtype": [r"\bbus\b"]},
    "two-wheeler": {
        "say": ["motorcycle", "motorbike", "bike", "scooter", "scooty",
                "बाइक", "मोटरसाइकिल", "स्कूटर", "स्कूटी",
                "বাইক", "মটৰচাইকেল", "মোটৰচাইকেল", "স্কুটাৰ", "স্কুটী"],
        "subtype": [r"\btwo-wheeler\b"],
    },
    "auto-rickshaw": {"say": ["auto", "rickshaw", "ऑटो", "रिक्शा", "অটো", "ৰিক্সা", "অটোৰিক্সা"], "subtype": [r"\bauto-rickshaw\b"]},
}

_DEVANAGARI_TOKEN_RE = re.compile(r"[ऀ-ॿ]+")
_LATIN_TOKEN_RE = re.compile(r"[a-z]+")
# Bengali-Assamese block (U+0980–U+09FF) — for as-IN vehicle tokenization. On
# Hindi/English text this matches nothing, so the token lists below are identical
# to before for those languages (additive; see _VEHICLE_TYPES note above).
_BENGALI_TOKEN_RE = re.compile(r"[ঀ-৿]+")

# Assamese attaches case/number/classifier morphemes DIRECTLY onto the noun, and
# STACKS them (গাড়ীখনৰ = car+classifier+genitive, বাছখনে = bus+classifier+agent),
# unlike Hindi's separate postpositions ("ट्रक से") -- so a bare whole-token match
# would miss most real Assamese vehicle mentions and the vehicle-pair override
# would silently fail for as-IN. So a Bengali-script alias also matches a token
# that is the alias followed by a run of these morphemes (greedily consumed, so
# stacked suffixes work). ⚠ machine-authored, pending native review. Every
# morpheme is Bengali-script, so a Devanagari/Latin token can never be an
# alias+morpheme -- Hindi/English matching is provably unchanged (a Hindi token
# like "बसों" still fails to match "बस", exactly as before). Greedy FULL-consume
# (not mere startswith) keeps it strict: a remainder must decompose ENTIRELY into
# known morphemes, so common non-vehicle words are not false-matched (কাৰণ
# "reason" = কাৰ+ণ, কাৰতুছ "cartridge", বাছনি "selection", চৰকাৰ "government" are
# all asserted safe in tests.py).
_AS_NOUN_MORPHEMES = (
    "কেইখন", "কেইটা", "খনী", "জনী", "টোৱে", "খনে", "বোৰ", "েৰে",
    "লৈ", "খন", "টো", "জন", "ৰে", "ৱে", "ত", "ৰ", "ক", "ে", "ই", "ও",
)
# Longest-first so the greedy stripper consumes multi-char morphemes whole.
_AS_NOUN_MORPHEMES_SORTED = tuple(sorted(_AS_NOUN_MORPHEMES, key=len, reverse=True))


def _as_suffix_run_only(rest: str) -> bool:
    """True if `rest` decomposes ENTIRELY into a run of Assamese noun morphemes
    (empty rest is trivially True). Greedy longest-first."""
    while rest:
        for m in _AS_NOUN_MORPHEMES_SORTED:
            if rest.startswith(m):
                rest = rest[len(m):]
                break
        else:
            return False   # a leftover char is not a morpheme -> not a suffixed form
    return True


def _token_names_vehicle(token: str, say_set: set) -> bool:
    """True if `token` names one of the vehicle aliases in `say_set` -- either
    exactly (all languages, unchanged) or, for a Bengali-script alias, the alias
    followed by a run of Assamese noun morphemes (as-IN only)."""
    if token in say_set:
        return True
    for alias in say_set:
        if token != alias and token.startswith(alias) and _as_suffix_run_only(token[len(alias):]):
            return True
    return False


def _mentioned_vehicle_types(text: str) -> set:
    """Canonical vehicle types explicitly named in the caller's words."""
    lower = (text or "").lower()
    tokens = (set(_DEVANAGARI_TOKEN_RE.findall(lower))
              | set(_LATIN_TOKEN_RE.findall(lower))
              | set(_BENGALI_TOKEN_RE.findall(lower)))
    return {canon for canon, spec in _VEHICLE_TYPES.items()
            if any(_token_names_vehicle(t, set(spec["say"])) for t in tokens)}


def _find_vehicle_pair_subtype(mentioned: set) -> Optional[str]:
    """The taxonomy subType naming ALL the mentioned vehicle types, if one
    exists (e.g. {car, truck} -> "Truck vs. Car – Speed Differential")."""
    for rec in classifier.INDEX:
        st = rec["subType"].lower()
        if all(any(re.search(p, st) for p in _VEHICLE_TYPES[m]["subtype"]) for m in mentioned):
            return rec["subType"]
    return None


# ── Same-vehicle-type collision override (Issue: "मेरी कार दूसरी कार से टकरा
# गई" -> agent asks the caller to confirm instead of recording Car vs. Car
# immediately) ──────────────────────────────────────────────────────────────
# _mentioned_vehicle_types above dedupes into a SET, so "car ... car" (the
# same type named twice, e.g. "my car" and "another car") collapses to
# {"car"} -- indistinguishable from a single passing mention of "car" (e.g.
# "my car broke down", not a collision at all). That single-element set can
# never trigger the two-distinct-type override above, so it fell through
# entirely to classify()'s fuzzy keyword/TF-IDF scoring -- which, even after
# fixing the हिंदी_glossary.json gap that dropped "कार" tokens outright
# (2026-07 fix), remains sensitive to phrasing the glossary/corpus doesn't
# happen to weight strongly, and produced a lowConfidence result for some
# real Hindi phrasings, sending the caller a clarifying question for what is
# unambiguous input ("my car collided with another car" IS Car vs. Car,
# deterministically, no LLM judgment needed). Fixed the same way as the
# two-distinct-type case: when the caller's OWN words name one vehicle type
# TWICE (not deduped) alongside a collision verb, and the taxonomy has an
# "X vs. X" record for that type (today: only Car vs. Car and Two-Wheeler
# vs. Two-Wheeler -- most types have no same-type record, so this correctly
# no-ops for them and classify() remains the only path), that record wins
# outright. Never fires on a single passing mention with no collision
# language ("my car broke down" stays with classify()'s own scoring).
_COLLISION_SIGNAL_RE = re.compile(
    r"\b(collision|collided|collide|crash(?:ed)?|struck|strike|rammed|smashed|slammed|hit)\b"
    r"|टक्कर|टकरा|भिड़ंत|भिड़|ठोकर|ठोक"
    # Bengali-Assamese collision verbs (as-IN) — ⚠ machine-authored, pending
    # native review. Additive: these never match Devanagari/Latin text, so
    # _mentions_collision is byte-identical for Hindi/English.
    r"|খুন্দা|খুন্দি|সংঘৰ্ষ|সংঘর্ষ|ভিৰি|গচক"
)


def _mentions_collision(text: str) -> bool:
    return bool(_COLLISION_SIGNAL_RE.search((text or "").lower()))


def _vehicle_type_mention_counts(text: str) -> dict:
    """Canonical vehicle type -> how many times ANY of its aliases appear in
    the caller's raw words, NOT deduped -- lets "कार ... कार" (the same type
    named twice) be told apart from a single passing mention. Same exact
    whole-token matching as _mentioned_vehicle_types (never a substring)."""
    lower = (text or "").lower()
    tokens = (_DEVANAGARI_TOKEN_RE.findall(lower) + _LATIN_TOKEN_RE.findall(lower)
              + _BENGALI_TOKEN_RE.findall(lower))  # Bengali block additive; no-op for Hindi/English
    counts: dict = {}
    for canon, spec in _VEHICLE_TYPES.items():
        say_set = set(spec["say"])
        n = sum(1 for t in tokens if _token_names_vehicle(t, say_set))
        if n:
            counts[canon] = n
    return counts


def _find_same_type_subtype(vehicle_type: str) -> Optional[str]:
    """The taxonomy's "<Type> vs. <Type>" record for this vehicle type, if
    one exists -- checked by the type's own subtype pattern matching TWICE
    within a single subType string, so this needs no hardcoded record names
    and correctly returns None for types with no same-type record."""
    pattern = _VEHICLE_TYPES[vehicle_type]["subtype"][0]
    for rec in classifier.INDEX:
        st = rec["subType"].lower()
        if len(re.findall(pattern, st)) >= 2:
            return rec["subType"]
    return None


_FLAG_NAMES = ["Conscious", "Breathing", "Trapped", "Heavy bleeding", "Fire", "Hazardous material"]

# Note: the local-signal -> flag backstop that used to live here has moved into
# local_extract.extract_signals_locally's "flag_determinations" output (which
# now covers hazards AND vitals, affirmed OR explicitly ruled out), consumed by
# _apply_local_signals_from_transcript. That output deliberately maps NO flag
# from the broad "vulnerableVictim" signal (child/pregnant/elderly/unconscious),
# preserving the rule that only a clean 1:1 correspondence becomes a flag --
# mapping it to "Heavy bleeding" once produced a false positive the instant a
# caller said "unconscious" with no bleeding at all.

# Speech-to-Text sometimes emits bracketed non-speech annotations for
# silence/background noise (observed live: a literal "{background}" token in
# the transcript) -- strip these before ever using raw transcript as a
# last-resort description fallback.
_TRANSCRIPT_ARTIFACT_RE = re.compile(r"[\{\[\(][^\}\]\)]{0,40}[\}\]\)]")


def _strip_transcript_artifacts(text: str) -> str:
    cleaned = _TRANSCRIPT_ARTIFACT_RE.sub(" ", text or "")
    return re.sub(r"\s+", " ", cleaned).strip()


@dataclass
class DispatcherState:
    language: str = _DEFAULT_LANGUAGE
    sub_type: Optional[str] = None
    category: Optional[str] = None
    description: str = ""
    vehicles_involved: Optional[int] = None
    casualties: Optional[int] = None
    flags: set = field(default_factory=set)
    flags_discussed: set = field(default_factory=set)  # flags asked about, active or not
    location: Optional[dict] = None  # {"lat", "lng", "label"}
    submitted: bool = False
    caller_transcript: str = ""  # accumulated raw transcript of what the caller has said
    description_set_explicitly: bool = False  # True once update_form_field(description) is called
    vulnerable_victim: bool = False  # child / pregnant / elderly / disabled person at risk (local_extract)


# Structured fields to ask about per curated category (beyond the baseline
# incidentType/location/description required for every incident -- see
# _compute_still_missing). Deliberately a data map, not model judgment -- the
# model's job is to phrase the question naturally, not decide what to ask.
#
# GROUPED (2026-07): related fields are grouped so they can be asked as ONE
# combined question instead of several separate turns. Each group has a list of
# field-items (with an individual EN hint) and, for multi-field groups, a
# "combined" EN hint. _compute_still_missing asks the combined question only when
# ALL of a group's fields are still missing (the common first-ask); if #6's
# widened extraction (or a prior answer) already filled some, the group
# dissolves into the individual per-field questions for just the remaining ones,
# so a field the caller effectively already answered is never re-asked. Every
# individual hint AND every combined hint has a canonical Hindi phrasing in
# dispatcher_hindi._CANONICAL_QUESTIONS (coverage asserted in tests.py).
#
# PRUNED (#2): a category only lists fields that actually apply to it (no vehicle
# count for a medical/casualty case, no injury field for a lone breakdown);
# everything else the caller implies in their narrative is auto-filled by #6 and
# therefore dropped from the questions asked out loud.

# Field-items (individual hints, used when a group is only partially missing).
_H_VEHICLES = {"field": "vehiclesInvolved", "hint": "how many vehicles were involved"}
_H_CASUALTIES = {"field": "casualties", "hint": "how many people are injured"}
_H_TRAPPED = {"field": "flag:Trapped", "hint": "whether anyone is trapped"}
_H_FIRE = {"field": "flag:Fire", "hint": "whether there is fire or a fuel leak"}
_H_HAZMAT = {"field": "flag:Hazardous material", "hint": "whether hazardous material is involved"}
_H_CONSCIOUS = {"field": "flag:Conscious", "hint": "whether the person is conscious"}
_H_BREATHING = {"field": "flag:Breathing", "hint": "whether the person is breathing"}
_H_BLEEDING = {"field": "flag:Heavy bleeding", "hint": "whether there is heavy bleeding"}

# Combined hints (asked as ONE question when ALL of a group's fields are missing).
_COMBINED_COUNT_INJURY_TRAPPED = "how many vehicles were involved, and whether anyone is injured or trapped"
_COMBINED_FIRE_HAZMAT = "whether there is any fire or a hazardous-material leak"
_COMBINED_VITALS = "whether the person is conscious and breathing, and whether there is heavy bleeding"
_COMBINED_INJURY_TRAPPED = "whether anyone is injured or trapped"
_COMBINED_COUNT_INJURY = "how many vehicles were involved, and whether anyone is injured"


def _group(fields: list[dict], combined: Optional[str] = None) -> dict:
    g = {"fields": fields}
    if combined:
        g["combined"] = combined
    return g


REQUIRED_FIELDS: dict[str, list[dict]] = {
    "Vehicle Collisions": [
        _group([_H_VEHICLES, _H_CASUALTIES, _H_TRAPPED], _COMBINED_COUNT_INJURY_TRAPPED),
        _group([_H_FIRE, _H_HAZMAT], _COMBINED_FIRE_HAZMAT),
    ],
    "Medical & Casualty": [
        _group([_H_CONSCIOUS, _H_BREATHING, _H_BLEEDING], _COMBINED_VITALS),
        _group([_H_CASUALTIES]),
    ],
    "Fire & Hazmat": [
        # Fire is a given (it's the category), so ask about hazmat + injury/trapped.
        _group([_H_CASUALTIES, _H_TRAPPED], _COMBINED_INJURY_TRAPPED),
        _group([_H_HAZMAT]),
    ],
    "Weather & Terrain Hazards": [
        _group([_H_VEHICLES, _H_CASUALTIES, _H_TRAPPED], _COMBINED_COUNT_INJURY_TRAPPED),
    ],
    "Infrastructure & Structures": [
        _group([_H_VEHICLES, _H_CASUALTIES], _COMBINED_COUNT_INJURY),
    ],
    "Breakdown & Cargo": [
        _group([_H_VEHICLES]),
    ],
    "Crime & Security": [
        _group([_H_CASUALTIES]),
    ],
    "Wildlife & Rare Situations": [
        _group([_H_VEHICLES, _H_CASUALTIES], _COMBINED_COUNT_INJURY),
    ],
}
DEFAULT_REQUIRED_FIELDS: list[dict] = [
    _group([_H_VEHICLES, _H_CASUALTIES], _COMBINED_COUNT_INJURY),
]

_TOOL_DECLARATIONS = [
    {
        "name": "search_incident_type",
        "description": (
            "Search the official incident taxonomy for the best-matching incident type given a "
            "free-text description of what happened. ALWAYS call this before telling the caller "
            "what type of incident this is -- never guess or invent an incident type yourself."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "description": {
                    "type": "STRING",
                    "description": "Free-text description of what happened, in your own words.",
                },
            },
            "required": ["description"],
        },
    },
    {
        "name": "search_incident_categories",
        "description": (
            "List all incident categories, or list the incident subtypes within one category. "
            "Use this if search_incident_type's top match doesn't sound right and you need to "
            "browse alternatives with the caller."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "category": {
                    "type": "STRING",
                    "description": "An exact category name to list subtypes for. Omit to list all categories.",
                },
            },
        },
    },
    {
        "name": "update_form_field",
        "description": (
            "Update one field of the incident report form. Call this immediately every time the "
            "caller gives you a new piece of information -- do not wait until the end of the call."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "field": {
                    "type": "STRING",
                    "enum": ["incidentType", "description", "vehiclesInvolved", "casualties", "flag"],
                    "description": "Which field to update.",
                },
                "sub_type": {
                    "type": "STRING",
                    "description": (
                        "Required when field=incidentType: the EXACT subType string returned by "
                        "search_incident_type or search_incident_categories -- never a paraphrase."
                    ),
                },
                "category": {
                    "type": "STRING",
                    "description": "Required when field=incidentType: the category the sub_type belongs to.",
                },
                "flag_name": {
                    "type": "STRING",
                    "enum": _FLAG_NAMES,
                    "description": "Required when field=flag: which condition this is.",
                },
                "flag_active": {
                    "type": "BOOLEAN",
                    "description": (
                        "Required when field=flag: true means the state named by flag_name is "
                        "confirmed TRUE, false means it is confirmed FALSE -- watch the polarity "
                        "carefully, it is NOT always 'true = bad'. For Trapped, Fire, and "
                        "Hazardous material: true means that hazard IS present (bad), false means "
                        "it is ruled out. For Conscious and Breathing: true means the person IS "
                        "conscious / IS breathing normally (good) -- so if the caller says "
                        "'unconscious', set Conscious to false, and if the caller says 'not "
                        "breathing' or 'struggling to breathe', set Breathing to false. For Heavy "
                        "bleeding: true means there IS heavy bleeding (bad)."
                    ),
                },
                "number_value": {
                    "type": "INTEGER",
                    "description": "Required when field=vehiclesInvolved or field=casualties.",
                },
                "text_value": {
                    "type": "STRING",
                    "description": "Required when field=description: a concise summary of what happened.",
                },
            },
            "required": ["field"],
        },
    },
    {
        "name": "get_current_location",
        "description": (
            "Get the caller's current GPS location from their device, if available. Call this "
            "once, early in the call, before asking the caller to describe their location."
        ),
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "submit_incident",
        "description": (
            "Submit the completed incident report. Only call this AFTER you have verbally "
            "summarized everything collected and the caller has explicitly confirmed (said yes, "
            "please submit, that's correct, or similar) -- never call this without an explicit "
            "verbal confirmation first."
        ),
        "parameters": {"type": "OBJECT", "properties": {}},
    },
]


# The exact, mandatory opening line per language -- India's real national
# highway helpline number is 1033, so this is treated like a scripted IVR
# greeting rather than left to the model's own phrasing. Enforced via a hard
# system-prompt instruction (see OPENING below) rather than backend-side TTS,
# since it's spoken words with no downstream data implications (unlike
# incident-type selection, which IS backend-validated) -- proportionate for
# a PoC, matching the project's existing "prompt-constrain what's low-stakes,
# code-validate what feeds real data" pattern.
_OPENING_LINE = {
    "en-IN": "Welcome to the 1033 Highway Helpline of India.",
    "hi-IN": "भारत की 1033 हाईवे हेल्पलाइन में आपका स्वागत है।",
}


class DispatcherSession:
    def __init__(self, websocket: WebSocket, language_code: str):
        self.websocket = websocket
        self.state = DispatcherState(language=language_code)
        self._pending_location: dict[str, "asyncio.Future"] = {}
        # Every WebSocket write in this class (and every subclass) goes through
        # this single lock (_safe_send_json / _safe_send_bytes), so concurrent
        # writers (keep-alive, audio streaming, status frames) can never
        # interleave frames on the same ASGI WebSocket -- a real reported bug
        # (a concurrent-write collision cut the closing briefing short).
        self._ws_send_lock: "asyncio.Lock" = asyncio.Lock()
        # Post-submission briefing: the browser's dispatch_update payload (the
        # SAME responder ETAs the dashboard displays) and its arrival event.
        self._dispatch_info: Optional[dict] = None
        self._dispatch_ready: "asyncio.Event" = asyncio.Event()

    async def _safe_send_json(self, payload: dict) -> None:
        try:
            async with self._ws_send_lock:
                await self.websocket.send_json(payload)
        except Exception:
            logger.debug("Could not send message on /ws/dispatcher (socket likely closed)", exc_info=True)

    async def _safe_send_bytes(self, data: bytes) -> bool:
        """Same lock-protected send discipline as _safe_send_json, for
        binary audio frames -- see the _ws_send_lock comment in __init__
        for why every WebSocket write in this class must go through one of
        these two methods, never self.websocket.send_bytes/send_json
        directly. Returns False (rather than raising) on failure so callers
        that need to know whether a chunk actually went out (unlike
        _safe_send_json's fire-and-forget JSON events) can react -- see
        _send_audio_chunks."""
        try:
            async with self._ws_send_lock:
                await self.websocket.send_bytes(data)
            return True
        except Exception:
            logger.debug("Could not send bytes on /ws/dispatcher (socket likely closed)", exc_info=True)
            return False

    def _is_critical(self) -> bool:
        """True when an injury or life-threatening condition is already known --
        anyone reported hurt (casualties > 0), someone unconscious, not breathing,
        bleeding heavily, trapped, a fire, or a vulnerable person at risk (child /
        pregnant / elderly / disabled). Drives the fast-track (#1/#4): skip the
        routine multi-fact safety questions AND the final confirmation and get the
        report submitted as soon as the three essentials (type, location,
        description) are in, so help can be arranged without delay. Reads only
        latched state (flags never un-set once set, casualties/vulnerable only
        ever become true), so once critical it stays critical. Polarity note:
        Conscious/Breathing are 'true = good', so DISCUSSED-but-not-active means
        the caller confirmed the bad state (unconscious / not breathing) -- same
        convention _tone_reminder and dispatch_briefing use. This remains a
        notification record only (Hard Rule 5): fast-tracking submission never
        implies auto-dispatch/tracking. Kept in lockstep with _tone_reminder's
        injury_reported set (plus Fire and vulnerable_victim, which escalate
        urgency even without a stated casualty count)."""
        return (
            (self.state.casualties or 0) > 0
            or self.state.vulnerable_victim
            or "Trapped" in self.state.flags
            or "Fire" in self.state.flags
            or "Heavy bleeding" in self.state.flags
            or ("Conscious" in self.state.flags_discussed and "Conscious" not in self.state.flags)
            or ("Breathing" in self.state.flags_discussed and "Breathing" not in self.state.flags)
        )

    def _field_unanswered(self, field: str) -> bool:
        if field.startswith("flag:"):
            return field.split(":", 1)[1] not in self.state.flags_discussed
        if field == "vehiclesInvolved":
            return self.state.vehicles_involved is None
        if field == "casualties":
            return self.state.casualties is None
        return False

    def _compute_still_missing(self) -> list[str]:
        missing = []
        if not self.state.sub_type:
            missing.append("the incident type (call search_incident_type)")
        if not self.state.location:
            missing.append("the location (call get_current_location)")
        if not self.state.description:
            missing.append("a short description of what happened")
        # Fast-track (#4): once a life-threatening condition is known, stop
        # asking the routine secondary safety/count questions -- the essentials
        # above are all that gate submission, and getting help moving fast wins.
        if self._is_critical():
            return missing
        groups = REQUIRED_FIELDS.get(self.state.category, DEFAULT_REQUIRED_FIELDS) if self.state.category else DEFAULT_REQUIRED_FIELDS
        for group in groups:
            fields = group["fields"]
            still = [item for item in fields if self._field_unanswered(item["field"])]
            if not still:
                continue
            # Combined question only when EVERY field in the group is still
            # missing (the common first-ask). Once #6/a prior answer has filled
            # some, the group dissolves to the individual questions for just the
            # remaining fields -- never re-asking one already answered.
            if "combined" in group and len(still) == len(fields):
                missing.append(group["combined"])
            else:
                missing.extend(item["hint"] for item in still)
        return missing

    def _tone_reminder(self) -> str:
        """Dynamic, not a fixed string -- escalates specifically when the
        caller has reported an injury or someone in danger. Confirmed live
        that a generic reminder alone still let the model respond to injury
        reports with a flat "noted" -- naming the injury signal explicitly,
        every single turn while it's true, makes the concern far more
        reliable than depending on the model to remember the system prompt's
        general instruction to escalate for distress."""
        injury_reported = (
            (self.state.casualties or 0) > 0
            or "Heavy bleeding" in self.state.flags
            or "Trapped" in self.state.flags
            or ("Conscious" in self.state.flags_discussed and "Conscious" not in self.state.flags)
            or ("Breathing" in self.state.flags_discussed and "Breathing" not in self.state.flags)
        )
        # Both variants must carry the speak-once exception -- this reminder
        # arrives with EVERY tool response, and telling the model to
        # "acknowledge before asking" on each one was itself nudging it to
        # speak again after every tool result, re-asking the question it had
        # just asked (the "repeats a few questions" report).
        if injury_reported:
            return (
                "The caller has reported an injury, someone trapped, or a person in danger. "
                "When you next speak, express real, sincere concern in your own words first "
                "(not a flat \"noted\" or \"okay\") -- this matters, sound genuinely worried "
                "for them, not like you are filling out a form. If you have not yet responded "
                "to the caller's latest statement, respond now -- never leave them in silence. "
                "But if you ALREADY spoke your response to it, say nothing more -- do not "
                "repeat or rephrase a question you are still waiting on."
            )
        return (
            "When you next speak, acknowledge what the caller just said warmly, seriously, and "
            "briefly (not upbeat) before asking your next question. If you have not yet "
            "responded to the caller's latest statement, respond now -- never leave them in "
            "silence. But if you ALREADY spoke your response to it, say nothing more -- do not "
            "repeat or rephrase a question you are still waiting on."
        )

    def _state_block(self) -> dict:
        """Common context merged into every tool response, so the model
        always gets fresh, unambiguous guidance for its very next utterance
        instead of depending on a system-prompt instruction it can drift
        away from over a long conversation. "next_question" (singular, not a
        list) removes any judgment call about which topic or what order to
        ask in -- confirmed via live testing that giving the model a list to
        interpret ("still_missing") let it wander to unrelated questions or
        a different order between runs and between languages; giving it one
        specific next topic each time does not."""
        missing = self._compute_still_missing()
        return {
            "still_missing": missing,
            "next_question": missing[0] if missing else None,
            "tone_reminder": self._tone_reminder(),
            # #4: when true, a life-threatening condition is already known -- the
            # model skips the summarize-and-confirm step and submits as soon as
            # next_question is null (see FAST-TRACK in the system instruction).
            "fast_track": self._is_critical(),
        }

    async def _apply_local_signals_from_transcript(self) -> None:
        """Deterministic backstop, run on every fragment of the caller's own
        speech (not tool calls): re-derive hazard signals from the full
        accumulated transcript and OR them into state. Never downgrades
        something already true, never needs the model to have called any
        tool -- this is what catches a hazard the model verbally understood
        but never recorded via update_form_field."""
        if not self.state.caller_transcript.strip():
            return
        # NOTE: deliberately does NOT auto-fill "description" from the raw
        # transcript here (an earlier version did). Confirmed live this
        # backfired: description must always be in ENGLISH regardless of
        # conversation language, which only the model can do (it requires
        # translating/summarizing, not just copying text) -- and satisfying
        # "next_question" for description this early, with raw untranslated
        # text, removed the model's own reason to ever call
        # update_form_field(field="description") with a proper English
        # summary. The FORM FILLING instruction now tells the model to set
        # this incrementally and always in English; _tool_submit_incident
        # still has a last-resort fallback for the rare case the model never
        # does, but it is no longer the first thing that happens here.
        signals = local_extract.extract_signals_locally(self.state.caller_transcript)
        # Safety-flag determinations from the narrative (hazards AND vitals),
        # each already resolved to affirm/negate by local_extract. A determined
        # flag -- whether present (True) or explicitly ruled out (False) -- is
        # marked flags_discussed so _compute_still_missing stops asking about it
        # (the caller effectively answered it in their narrative). Guarded by
        # "not already discussed" so this NEVER downgrades or overrides a value
        # the model already recorded via update_form_field, or an earlier
        # determination -- same OR-only, never-downgrade discipline the old
        # affirm-only loop had. (local_extract deliberately maps no flag from its
        # broad "vulnerableVictim" signal -- see this file's git history for why
        # child/pregnant/elderly must not become a "Heavy bleeding" false
        # positive -- so that exclusion is preserved here by construction.)
        for flag_name, value in signals.get("flag_determinations", {}).items():
            if flag_name not in _FLAG_NAMES or flag_name in self.state.flags_discussed:
                continue
            self.state.flags_discussed.add(flag_name)
            if value:
                self.state.flags.add(flag_name)
            else:
                self.state.flags.discard(flag_name)
            await self._safe_send_json({
                "type": "form_update", "field": "flag",
                "value": {"flag_name": flag_name, "flag_active": bool(value)},
            })
        # Casualties -- 0 is a real value now ("no one hurt" -> 0), so guard on
        # "is not None", not truthiness, so a confirmed zero still drops the
        # "how many injured?" question instead of leaving it None/unasked.
        if self.state.casualties is None and signals.get("estimatedCasualties") is not None:
            self.state.casualties = signals["estimatedCasualties"]
            await self._safe_send_json({
                "type": "form_update", "field": "casualties", "value": self.state.casualties,
            })
        # Vulnerable victim (child / pregnant / elderly / disabled at risk) --
        # OR-only latch, never un-set. Deliberately no form_update event and no
        # flag (mirrors the flag-determination note above: local_extract maps no
        # safety flag from this broad signal on purpose). It only feeds
        # _is_critical so the fast-track fires for an at-risk person even when no
        # explicit casualty count or hazard flag has been stated yet.
        if not self.state.vulnerable_victim and signals.get("vulnerableVictim"):
            self.state.vulnerable_victim = True
        # Incident-type backstop, same rule-first pattern as the flag/count
        # backstops above (real reported bug this closes: the caller described
        # a car-on-car collision, the model recorded the DESCRIPTION but never
        # called search_incident_type, then asked "what kind of incident was
        # it?" -- flags and counts were protected against exactly this
        # forgetting, incident type was not). Runs the caller's own
        # accumulated words through the SAME deterministic classification
        # path the search tool uses (vehicle-pair + same-type-collision
        # overrides + keyword classifier) and applies only a CONFIDENT match,
        # only while no type has been recorded yet -- the model can still
        # correct it later via search_incident_categories + update_form_field.
        if self.state.sub_type is None:
            cleaned = _strip_transcript_artifacts(self.state.caller_transcript)
            if cleaned:
                result = self._classify_incident_text(cleaned)
                if result.get("subType") and not result.get("lowConfidence"):
                    logger.info("Incident-type backstop applied from transcript: %s",
                                result["subType"])
                await self._apply_classification(result)

        # Narrative vehicle count -- LAST, deliberately after the incident-type
        # backstop. That backstop's vehicle-pair / same-type-collision overrides
        # set an implied count of 2 for a two-vehicle collision ("a car hit a
        # truck", "one car hit another car"), and _apply_classification only
        # fills vehicles_involved when it is still None. Extracting a count here
        # FIRST would let a singular narrative match ("one car ...") beat that
        # implied 2 and record the wrong count; running last means the override
        # wins for collisions, while a genuine single-vehicle narrative ("one
        # car broke down") still gets its 1.
        if self.state.vehicles_involved is None and signals.get("estimatedVehiclesInvolved"):
            self.state.vehicles_involved = signals["estimatedVehiclesInvolved"]
            await self._safe_send_json({
                "type": "form_update", "field": "vehiclesInvolved", "value": self.state.vehicles_involved,
            })

    # ── Tools ──────────────────────────────────────────────────────────────

    async def _apply_incident_type(self, sub_type: str, category_hint: Optional[str] = None) -> bool:
        """Validate sub_type against the real taxonomy and, if valid, apply it
        to state and push a form_update. Returns False (no state change) if
        sub_type doesn't match a real record exactly."""
        rec = classifier._find_exact(sub_type)
        if not rec:
            return False
        self.state.sub_type = rec["subType"]
        self.state.category = classifier._CATEGORY_MAP.get(rec["subType"], category_hint or "Other")
        await self._safe_send_json({
            "type": "form_update", "field": "incidentType",
            "value": {"subType": self.state.sub_type, "category": self.state.category},
        })
        return True

    def _classify_incident_text(self, description: str) -> dict:
        """The deterministic classification path shared by the
        search_incident_type tool AND the transcript backstop in
        _apply_local_signals_from_transcript: keyword/TF-IDF classifier,
        upgraded by the vehicle-pair and same-type-collision overrides."""
        result = classifier.guess(description or "")
        logger.info("Incident search: %r -> %s (conf %s)",
                    (description or "")[:200], result.get("subType"), result.get("confidence"))
        # Deterministic vehicle-pair override: if the caller's words name two
        # distinct vehicle types and the taxonomy has a subType naming both,
        # that beats whatever keyword-overlap scoring picked -- this is the
        # "कार की ट्रक से टक्कर -> Car vs. Car Collision" fix, done in code
        # rather than trusting the model to notice the mismatch.
        mentioned = _mentioned_vehicle_types(description)
        if len(mentioned) == 2:
            pair_subtype = _find_vehicle_pair_subtype(mentioned)
            if pair_subtype:
                if pair_subtype != result.get("subType"):
                    logger.info("Vehicle-pair override: %s -> %s (mentioned: %s)",
                                result.get("subType"), pair_subtype, sorted(mentioned))
                result["subType"] = pair_subtype
                result["category"] = classifier._CATEGORY_MAP.get(pair_subtype, "Other")
                result["confidence"] = 0.9
                result["lowConfidence"] = False
                # The caller named exactly two vehicles -- the count is known,
                # don't make the agent ask "how many vehicles?" right after
                # the caller just said "my car hit a truck". Minimum bound;
                # update_form_field can still overwrite with a caller
                # correction. Set whenever the deterministic evidence holds,
                # NOT only when the subtype needed changing -- the classifier
                # often already picks the right record on its own, and the
                # implied count is just as known in that case.
                result["impliedVehicleCount"] = 2
        elif len(mentioned) == 1:
            # Same-vehicle-type-twice override (see _find_same_type_subtype's
            # comment): "my car collided with another car" names "car" TWICE
            # in the caller's raw words with collision language, not once --
            # _mentioned_vehicle_types alone can't see that (it dedupes into
            # a set), so count raw mentions separately.
            only_type = next(iter(mentioned))
            counts = _vehicle_type_mention_counts(description)
            if counts.get(only_type, 0) >= 2 and _mentions_collision(description):
                same_subtype = _find_same_type_subtype(only_type)
                if same_subtype:
                    if same_subtype != result.get("subType"):
                        logger.info("Same-type-collision override: %s -> %s (type: %s, mentions: %d)",
                                    result.get("subType"), same_subtype, only_type, counts[only_type])
                    result["subType"] = same_subtype
                    result["category"] = classifier._CATEGORY_MAP.get(same_subtype, "Other")
                    result["confidence"] = 0.9
                    result["lowConfidence"] = False
                    # Same reasoning as the pair override: "car collided with
                    # another car" names two vehicles.
                    result["impliedVehicleCount"] = 2
        return result

    async def _apply_classification(self, result: dict) -> None:
        """Apply a confident _classify_incident_text result to state: the
        incident type itself, plus the deterministically-implied vehicle
        count when one of the vehicle overrides established it (only if the
        count isn't already known -- never overwrites the caller's own
        number)."""
        sub_type = result.get("subType")
        if sub_type and not result.get("lowConfidence"):
            await self._apply_incident_type(sub_type, result.get("category"))
        implied = result.get("impliedVehicleCount")
        if implied and self.state.vehicles_involved is None:
            self.state.vehicles_involved = int(implied)
            await self._safe_send_json({
                "type": "form_update", "field": "vehiclesInvolved", "value": int(implied),
            })

    async def _tool_search_incident_type(self, description: str = "") -> dict:
        result = self._classify_incident_text(description)
        # Hindi conversations were unreliable at the model completing a
        # SEPARATE update_form_field(field="incidentType", ...) call right
        # after this search -- confirmed live: the model would sometimes move
        # on without ever confirming the type, then get stuck later when
        # submit_incident correctly refused to submit without one, looping on
        # "what kind of incident was this?" with no way to recover mid-call.
        # Apply a confident match immediately here instead of requiring a
        # second precise round-trip. The model can still correct this later
        # via search_incident_categories + update_form_field if the caller
        # says this match is wrong.
        await self._apply_classification(result)
        result.update(self._state_block())
        return result

    async def _tool_search_incident_categories(self, category: Optional[str] = None) -> dict:
        if category:
            return {"category": category, "subTypes": classifier.get_subtypes_for(category)}
        return {"categories": classifier.get_categories()}

    async def _tool_update_form_field(
        self,
        field: Optional[str] = None,
        sub_type: Optional[str] = None,
        category: Optional[str] = None,
        flag_name: Optional[str] = None,
        flag_active: bool = True,
        number_value: Optional[int] = None,
        text_value: Optional[str] = None,
    ) -> dict:
        if not field:
            # Some OpenAI-style models omit `field` even though the schema
            # requires it (observed live with Novita models: {"flag_name":
            # "Trapped", "flag_active": false}). Infer it ONLY when the other
            # arguments make it unambiguous; a bare number_value could be
            # vehicles OR casualties, so that still errors and the model retries.
            if flag_name:
                field = "flag"
            elif sub_type:
                field = "incidentType"
            elif text_value is not None and number_value is None:
                field = "description"
            else:
                return {"ok": False, "error": "field is required (one of incidentType, description, "
                                              "vehiclesInvolved, casualties, flag)"}
        if field == "incidentType":
            if not sub_type:
                return {"ok": False, "error": "sub_type is required for field=incidentType"}
            if not await self._apply_incident_type(sub_type, category):
                return {
                    "ok": False,
                    "error": f"{sub_type!r} is not a real incident type -- call search_incident_type "
                             "or search_incident_categories first and use the exact value returned.",
                }
        elif field == "description":
            if text_value is None:
                return {"ok": False, "error": "text_value is required for field=description"}
            self.state.description = text_value
            self.state.description_set_explicitly = True
            await self._safe_send_json({"type": "form_update", "field": "description", "value": text_value})
        elif field == "vehiclesInvolved":
            if number_value is None:
                return {"ok": False, "error": "number_value is required for field=vehiclesInvolved"}
            self.state.vehicles_involved = int(number_value)
            await self._safe_send_json({"type": "form_update", "field": "vehiclesInvolved", "value": int(number_value)})
        elif field == "casualties":
            if number_value is None:
                return {"ok": False, "error": "number_value is required for field=casualties"}
            self.state.casualties = int(number_value)
            await self._safe_send_json({"type": "form_update", "field": "casualties", "value": int(number_value)})
        elif field == "flag":
            if not flag_name or flag_name not in _FLAG_NAMES:
                return {"ok": False, "error": f"flag_name must be one of {_FLAG_NAMES}"}
            self.state.flags_discussed.add(flag_name)
            if flag_active:
                self.state.flags.add(flag_name)
            else:
                self.state.flags.discard(flag_name)
            await self._safe_send_json({
                "type": "form_update", "field": "flag",
                "value": {"flag_name": flag_name, "flag_active": bool(flag_active)},
            })
        else:
            return {"ok": False, "error": f"Unknown field {field!r}"}
        return {"ok": True, **self._state_block()}

    async def _tool_get_current_location(self) -> dict:
        if self.state.location:
            return {"status": "already_have_location", **self.state.location, **self._state_block()}
        request_id = str(uuid.uuid4())
        fut: "asyncio.Future" = asyncio.get_event_loop().create_future()
        self._pending_location[request_id] = fut
        await self._safe_send_json({"type": "request_location", "requestId": request_id})
        try:
            return await asyncio.wait_for(fut, timeout=_LOCATION_TIMEOUT_S)
        except asyncio.TimeoutError:
            self._pending_location.pop(request_id, None)
            return {"status": "unavailable", "error": "Location request timed out.", **self._state_block()}

    async def _tool_submit_incident(self) -> dict:
        # Last-resort backstop only -- if the model never explicitly called
        # update_form_field(field="description", ...) despite being told to
        # do so incrementally and in English, fall back to the accumulated
        # raw transcript rather than blocking submission forever. This is
        # NOT translated (no local translation engine available), so it may
        # not be in English if the caller spoke Hindi -- an accepted, rare
        # last resort, not the primary path (see FORM FILLING in the system
        # instruction, which is the primary path and should make this rare).
        if not self.state.description and self.state.caller_transcript.strip():
            cleaned = _strip_transcript_artifacts(self.state.caller_transcript)
            if cleaned:
                self.state.description = cleaned[:500]
                await self._safe_send_json({"type": "form_update", "field": "description", "value": self.state.description})
        blocking = [
            m for m in self._compute_still_missing()
            if "incident type" in m or "location" in m or "description" in m
        ]
        if blocking:
            return {"ok": False, "error": f"Cannot submit yet -- still missing: {'; '.join(blocking)}", **self._state_block()}
        payload = {
            "subType": self.state.sub_type,
            "category": self.state.category,
            "description": self.state.description,
            "vehiclesInvolved": self.state.vehicles_involved,
            "casualties": self.state.casualties,
            "flags": sorted(self.state.flags),
            "location": self.state.location,
        }
        self.state.submitted = True
        await self._safe_send_json({"type": "submitted", "incident": payload})
        logger.info("========================\n"
                    "Stage 2\n"
                    "submit_incident completed\n"
                    "========================")
        # The model's job ends with this one acknowledgment; the session then
        # waits for the browser's dispatch_update and delivers the closing
        # briefing (see HindiDispatcherSession._deliver_dispatch_briefing).
        return {
            "ok": True,
            "next_step": (
                "Report submitted successfully. Tell the caller their incident has been "
                "registered and that you are now checking which emergency services are "
                "responding -- ask them to stay on the line for just a moment. This is the "
                "LAST thing you say in this call -- after this one sentence, say nothing "
                "more, do not say goodbye, and do not call any more tools."
            ),
        }

    async def _dispatch_tool(self, name: str, args: dict) -> dict:
        handlers = {
            "search_incident_type": self._tool_search_incident_type,
            "search_incident_categories": self._tool_search_incident_categories,
            "update_form_field": self._tool_update_form_field,
            "get_current_location": self._tool_get_current_location,
            "submit_incident": self._tool_submit_incident,
        }
        handler = handlers.get(name)
        if handler is None:
            logger.warning("Unknown tool requested: %r", name)
            return {"ok": False, "error": f"Unknown tool {name!r}"}
        logger.info("Tool call: %s(%s)", name, json.dumps(args, ensure_ascii=False, default=str)[:300])
        try:
            result = await handler(**args)
            logger.info("Tool result: %s -> %s", name,
                        json.dumps(result, ensure_ascii=False, default=str)[:300])
            return result
        except Exception:
            logger.exception("Tool %s failed", name)
            return {"ok": False, "error": "Internal error executing this tool -- please try again."}

    # ── Session lifecycle ───────────────────────────────────────────────────

    async def _keepalive(self) -> None:
        """Sends a lightweight JSON frame every _KEEPALIVE_INTERVAL_S for the
        whole call, so no idle stretch on this WebSocket (waiting on
        dispatch_update, between briefing segments, or just a normal
        conversational pause) can plausibly trip a proxy's idle-connection
        timeout -- see _KEEPALIVE_INTERVAL_S comment for the real bug this
        fixes. The frontend safely ignores this event type already."""
        try:
            while True:
                await asyncio.sleep(_KEEPALIVE_INTERVAL_S)
                await self._safe_send_json({"type": "keepalive"})
        except asyncio.CancelledError:
            pass
