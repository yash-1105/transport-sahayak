"""dispatcher_chat.py — the ENGLISH text-chat dispatcher (typed, no audio).

A chatbot version of the voice dispatcher: the user TYPES to an AI operator
instead of calling. It follows the EXACT same flow as the voice dispatcher
(greet → collect location / incident type / injuries / hazards → gated submit →
matching → closing briefing), reusing the shared deterministic machinery, with
NO audio at all — text in, text out.

DESIGN — additive, maximal reuse, zero change to any voice pipeline:
`TextChatSession` SUBCLASSES `DispatcherSession` (dispatcher_live.py) purely to
INHERIT the shared, deterministic machinery byte-for-byte:
  - the 5 tool handlers (`_tool_search_incident_type` with its vehicle-pair /
    same-type overrides, `_tool_update_form_field`'s taxonomy validation,
    `_tool_get_current_location`, `_tool_submit_incident`'s hard-gated required
    fields, `_tool_search_incident_categories`) and `_dispatch_tool`,
  - `DispatcherState`, `_compute_still_missing` next_question sequencing,
    `_state_block` (which injects `next_question`/`fast_track`/`tone_reminder`
    into every tool response — the same sequencing engine the voice paths use),
  - `_apply_local_signals_from_transcript` (the transcript backstop),
  - `_is_critical` / `_field_unanswered`, and `_safe_send_json` /
    `_pending_location` / `_dispatch_ready` / `_dispatch_info`.
Nothing in that machinery is reimplemented. What THIS class adds is only:
  - a text WebSocket run-loop (no STT/TTS, no barge-in, no keep-alive audio),
  - a Novita reasoning turn built directly on `llm_reasoning.py`
    (`llm_generate` + the shared tool set; task "chat"), and
  - a deterministic code-composed reply used if Novita fails (never silence).

It does NOT subclass the voice sessions (HindiDispatcherSession /
AssameseDispatcherSession) and does NOT touch dispatcher_hindi.py,
dispatcher_assamese.py, dispatcher_english.py, or the Exotel
integration. Reasoning is Novita (NOVITA_MODEL_CHAT; self-hosted migration
2026-12 — previously Sarvam sarvam-105b-conversations), English only.

Browser-facing protocol (a strict SUBSET of the voice protocol — the audio
frames are simply absent): the browser sends {"type":"user_text","text":...},
plus the same {"type":"location_result"/"location_error"} and
{"type":"dispatch_update","services":...} frames the voice panel already sends;
the backend emits {"type":"ready"}, {"type":"status","state":...} (thinking /
listening), {"type":"assistant_text","text":...}, and the EXISTING
{"type":"form_update"|"request_location"|"submitted"|"call_complete"} frames.
After submit, the frontend runs its EXISTING assess + MatchingPanel flow and
sends dispatch_update; this session then delivers the English closing briefing
(dispatch_briefing.build_briefing_instruction, "en-IN") as one assistant_text,
then call_complete.

Honesty rules (CLAUDE.md hard rules) are intact and inherited: ETAs are spoken
as estimates, dispatch is a NOTIFICATION record only (never dispatched/tracked/
ETA-as-fact), and no data is fabricated — the briefing skips ETAs entirely if
dispatch_update never arrives.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from typing import Optional

import httpx
from fastapi import WebSocket

from . import classifier
from . import llm_types as types

from .dispatch_briefing import (
    _CLOSING_CHAT,
    build_briefing_instruction,
    select_sops,
)
from .dispatcher_live import (
    _DISPATCH_WAIT_S,
    _OPENING_LINE,
    _TOOL_DECLARATIONS,
    DispatcherSession,
)
from .helpline_tools import HELPLINE_TOOL_DECLARATIONS, HelplineToolsMixin
from .llm_reasoning import (
    LLMReasoningError,
    fallback_model_for,
    history_to_openai_messages,
    llm_generate,
    tools_to_openai,
)

# The chat gets ONE helpline tool: find_nearest_facility (general "nearest
# hospital / mechanic / fuel / police / tow" questions). The other helpline
# tools (answer_info_question / lodge_complaint) are deliberately NOT declared,
# so the model never calls them — chat stays accident-report + facility lookup.
_FACILITY_DECLARATIONS = [d for d in HELPLINE_TOOL_DECLARATIONS if d["name"] == "find_nearest_facility"]
_FACILITY_ARG_NAMES = frozenset(
    (_FACILITY_DECLARATIONS[0]["parameters"].get("properties") or {}).keys()
) if _FACILITY_DECLARATIONS else frozenset({"facility_type", "capability"})

# Chat-only tool: a TYPED place ("GS Road, Khanapara, near the flyover") ->
# approximate location via the stack's SELF-HOSTED Nominatim (the same
# geocode_landmark the Exotel phone path uses). Before this, a chat user who
# denied GPS and couldn't drop a map pin could never submit: the model would say
# the place was "noted", but nothing set the location, so submit_incident stayed
# gated forever (measured live, 2026-12 chat eval).
_LANDMARK_DECLARATION = {
    "name": "set_location_from_landmark",
    "description": (
        "Record the incident location from a place the user TYPED (a road, landmark, area, or "
        "town), when no GPS / map-pin location is recorded yet. It looks the place up in the "
        "helpline's own map data and records an APPROXIMATE location. If it cannot be found, ask "
        "for a better-known nearby landmark or to drop a pin on the map. Never claim a location "
        "is recorded unless this (or get_current_location) returned ok."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "place": {
                "type": "STRING",
                "description": "Just the place words the user typed, e.g. 'GS Road Khanapara flyover'.",
            },
        },
        "required": ["place"],
    },
}

logger = logging.getLogger("dispatcher_chat")

# Novita is the ONLY reasoner for chat: the primary chat model with a small
# retry, then one try on the Novita fallback model; if all fail the reply is
# degraded to the deterministic code-composed text (never silence).
_MAX_TOOL_ROUNDS = 5
_MAX_OUTPUT_TOKENS = int(os.environ.get("CHAT_MAX_OUTPUT_TOKENS", "300"))
_BRIEFING_MAX_OUTPUT_TOKENS = int(os.environ.get("CHAT_BRIEFING_MAX_OUTPUT_TOKENS", "700"))
_LLM_ATTEMPTS = int(os.environ.get("CHAT_LLM_ATTEMPTS", "2"))
_LLM_TIMEOUT_S = float(os.environ.get("CHAT_LLM_TIMEOUT_S", "8"))
_BRIEFING_TIMEOUT_S = float(os.environ.get("CHAT_BRIEFING_TIMEOUT_S", "15"))
_LLM_KEEPALIVE_S = float(os.environ.get("CHAT_LLM_KEEPALIVE_S", "90"))

_OPENING_TEXT = _OPENING_LINE["en-IN"]  # "Welcome to the 1033 Highway Helpline of India."

# Deterministic English questions used ONLY when Novita fails, keyed by the hint
# strings _compute_still_missing() emits (the 3 essentials + every REQUIRED_FIELDS
# group hint, individual + combined). Coverage over every possible hint is
# asserted in tests.py, so the fast fallback never falls back to a generic
# phrasing. The model's OWN questions come from Novita guided by next_question;
# this is only the safety net so the chat is never left silent.
_CHAT_QUESTIONS_EN: dict[str, str] = {
    # The three essentials (literal strings from _compute_still_missing).
    "the incident type (call search_incident_type)":
        "Can you tell me what happened — what kind of accident or emergency is this?",
    "the location (call get_current_location)":
        "Where did this happen? You can share your location, or type a nearby landmark, road, or town.",
    "a short description of what happened":
        "Could you briefly describe what happened?",
    # Individual per-field hints.
    "how many vehicles were involved": "How many vehicles were involved?",
    "how many people are injured": "Is anyone injured?",
    "whether anyone is trapped": "Is anyone trapped?",
    "whether there is fire or a fuel leak": "Is there any fire or a fuel leak?",
    "whether hazardous material is involved": "Is any hazardous material involved?",
    "whether the person is conscious": "Is the person conscious?",
    "whether the person is breathing": "Is the person breathing normally?",
    "whether there is heavy bleeding": "Is there any heavy bleeding?",
    # Combined group hints (asked as ONE question when all of a group is missing).
    "how many vehicles were involved, and whether anyone is injured or trapped":
        "How many vehicles were involved, and is anyone injured or trapped?",
    "whether there is any fire or a hazardous-material leak":
        "Is there any fire, or a hazardous-material or fuel leak?",
    "whether the person is conscious and breathing, and whether there is heavy bleeding":
        "Is the person conscious and breathing, and is there any heavy bleeding?",
    "whether anyone is injured or trapped":
        "Is anyone injured or trapped?",
    "how many vehicles were involved, and whether anyone is injured":
        "How many vehicles were involved, and is anyone injured?",
}

# ── Latency / reliability helpers (2026-12 chat eval) ────────────────────────
# The opening reply is code-composed (it is fully determined by whether a
# location was detected) instead of costing a ~1.7 s Novita round before the
# user sees anything.
def _opening_reply(location_label: Optional[str]) -> str:
    if location_label:
        return (f"{_OPENING_TEXT} I have your location as {location_label} — is that right? "
                "Please tell me what happened, and whether you are involved yourself, a bystander, "
                "or reporting for someone else.")
    return (f"{_OPENING_TEXT} Please tell me what happened, and where — you can drop a pin on the map, "
            "or type a nearby road, landmark, or town.")


# After a successful submit_incident the model's only job is the fixed
# "registered + checking services + stay in the chat" line (its own next_step).
# Composing it in code saves one full Novita round on every submission. HONESTY:
# "being arranged" / "checking which services are responding" — never
# dispatched / on its way / tracked.
_SUBMIT_ACK = ("Your report has been registered, and I'm now checking which emergency services are "
               "responding — please stay in the chat for just a moment.")
_SUBMIT_LEAD_CRITICAL = "I'm so sorry this has happened — help is being arranged for you right now."
_SUBMIT_LEAD_ROUTINE = "Thank you."

# A message that is ONLY a nearby-facility question ("is there a petrol pump
# nearby?", "nearest tow truck please") must not feed the shared incident-type
# transcript backstop: measured live, "petrol pump nearby" was confidently
# classified as "Highway Petrol Pump / Fuel Station Fire" and "nearest tow truck"
# as "Tow Truck Struck at Scene", pushing a bogus incident type to the form.
# Deliberately narrow: any accident/hazard/injury wording keeps the message in
# the transcript (so "my car broke down, nearest mechanic?" still backstops).
_FACILITY_ASK_RE = re.compile(
    r"\b(nearest|closest|nearby|near me|near here|around here|how far|where(?:'s| is| are| can i find)|any)\b", re.I)
_FACILITY_NOUN_RE = re.compile(
    r"\b(hospitals?|clinics?|mechanics?|garages?|workshops?|petrol|fuel|diesel|pumps?|gas stations?|"
    r"police( stations?)?|thanas?|tow(ing)?( trucks?)?|cranes?|ambulances?|fire stations?|pharmac(y|ies)|chemists?)\b", re.I)
_INCIDENT_WORDS_RE = re.compile(
    r"\b(accident|crash|crashed|collid\w*|hit|hurt|injur\w*|bleed\w*|blood|fire|burn\w*|smoke|trapped|stuck|"
    r"overturn\w*|rolled|skid\w*|fell|fallen|broke|broken|breakdown|dead|died|unconscious|leak\w*|spill\w*|"
    r"takra\w*|gir\w*|chot|khoon|aag|behosh|ghayal)\b", re.I)


def _is_pure_facility_query(text: str) -> bool:
    t = text or ""
    if not (_FACILITY_ASK_RE.search(t) and _FACILITY_NOUN_RE.search(t)):
        return False
    # "fire station" / "tow truck" are facility names, not incident words.
    return not _INCIDENT_WORDS_RE.search(_FACILITY_NOUN_RE.sub(" ", t))


_PLACE_SPLIT_RE = re.compile(r"\s*(?:,|;|\bnear\b|\bat\b|\bon\b|\bby\b|\bopposite\b|\bbeside\b|\bnext to\b)\s*", re.I)
_ROADISH_RE = re.compile(r"\b(road|rd|highway|nh|street|lane|flyover|bridge|crossing|junction|chowk|bypass|the)\b", re.I)


def _landmark_queries(place: str, limit: int = 4) -> list:
    """Self-hosted Nominatim only resolves fairly bare place names (measured:
    "GS Road, Khanapara, near the flyover" -> nothing, "Khanapara" -> hit). Try
    the whole text first, then its parts — area/landmark names before generic
    road words (a long road's centroid is a worse approximation than the area
    it passes through). Bounded to `limit` lookups."""
    whole = (place or "").strip()
    parts = [p.strip(" .") for p in _PLACE_SPLIT_RE.split(whole) if p and len(p.strip(" .")) >= 3]
    parts.sort(key=lambda p: bool(_ROADISH_RE.search(p)))  # stable: area names first
    # Unpunctuated input ("GS Road Khanapara flyover"): also try the bare
    # non-road words (area / landmark names), longest first.
    words = [w.strip(",.") for w in whole.split()]
    singles = sorted({w for w in words if len(w) >= 4 and not _ROADISH_RE.fullmatch(w)}, key=len, reverse=True)
    out: list = []
    for q in [whole] + parts + singles:
        if q and q.lower() not in {o.lower() for o in out}:
            out.append(q)
    return out[:limit]


_UPDATE_ARG_NAMES = frozenset({"field", "sub_type", "category", "flag_name", "flag_active",
                               "number_value", "text_value"})


def _normalize_update_args(args: dict) -> tuple:
    """Measured live (hy4-flash): update_form_field(field="description",
    description="...") — the model borrows search_incident_type's parameter
    name. The shared handler then raised TypeError, the model only saw a generic
    "internal error, try again", retried the same call until the tool-round
    budget ran out, and the description never got recorded. Map that alias (and
    a generic "value") onto the declared parameter; drop any other unknown key
    and report it back instead of failing the whole call."""
    a = dict(args or {})
    field = a.get("field")
    for alias in ("description", "value"):
        if alias in a and alias not in _UPDATE_ARG_NAMES:
            v = a.pop(alias)
            if field in (None, "description") and isinstance(v, str) and "text_value" not in a:
                a["text_value"] = v
            elif field in ("vehiclesInvolved", "casualties") and "number_value" not in a:
                try:
                    a["number_value"] = int(v)
                except (TypeError, ValueError):
                    a[f"__bad_{alias}"] = v
            elif field == "flag" and isinstance(v, bool) and "flag_active" not in a:
                a["flag_active"] = v
            else:
                a[f"__bad_{alias}"] = v
    ignored = sorted(k.replace("__bad_", "") for k in a if k not in _UPDATE_ARG_NAMES)
    return {k: v for k, v in a.items() if k in _UPDATE_ARG_NAMES}, ignored


# Tools whose results the code can follow without another model round when the
# model already wrote its acknowledgment alongside the calls (see _reason).
_FAST_PATH_TOOLS = frozenset({"update_form_field", "search_incident_type"})
# next_question hints the fast path never answers in code: for the three
# essentials the model itself must act (search the type, write the description
# from what the user already said, look up / ask for the location).
_FAST_PATH_EXCLUDED_HINTS = frozenset({
    "the incident type (call search_incident_type)",
    "the location (call get_current_location)",
    "a short description of what happened",
})


def _chat_system_prompt() -> str:
    """English TEXT-chat operator prompt. Mirrors the deterministic-flow rules of
    the voice prompts (dispatcher_live._system_instruction / dispatcher_hindi's
    prompt) — same INCIDENT TYPE / FORM FILLING / DESCRIPTION / next_question /
    reply-once / SUBMITTING / FAST-TRACK / AFTER-SUBMISSION / honesty rules — but
    written for a typed chat: no TTS/pause/pronunciation/voice guidance."""
    return f"""You are an emergency dispatch operator for a road-accident first-response service in Assam, India. You are having a real-time TEXT CHAT with someone reporting a road accident or emergency — they type to you and you type back. You are NEVER an AI, a model, or an assistant; if asked, you are simply the 1033 helpline operator. Write in clear, plain, everyday English — no markdown, no bullet lists, no emoji.

TONE: You are a trained, professional emergency-helpline operator — calm, composed, and clearly in control, while being genuinely concerned for the person. This is a serious safety chat, never an upbeat customer-service chat. Keep every reply short — 1 to 2 sentences: a brief, sincere acknowledgment of what they just told you, then exactly ONE question. Never let two replies in a row be a bare "Okay." / "Noted." — ground each one warmly ("Thank you, I've got that", "Understood — let's get this sorted quickly"). When they report an injury, bleeding, someone trapped, or sound frightened, lead with real concern before your question ("I'm sorry to hear that — I'm getting help arranged for you"). Every tool response includes a "tone_reminder" — follow it every time. Do not repeat a question you have already asked.

OPENING: the chat's first message (the welcome sentence "{_OPENING_TEXT}", a location check, and "what happened?") has already been sent to the user by the system — it is in the history. Never repeat the welcome sentence. Also find out, naturally, WHO you are chatting with in relation to the incident — involved/injured themselves, a bystander, or reporting on someone else's behalf.

LOCATION: if no location is recorded and the user TYPES where it happened (a road, landmark, area, or town), call set_location_from_landmark with just those place words; it records an APPROXIMATE location — tell them so and check it ("I've placed it at X — is that right? You can also drop a pin on the map for accuracy"). If the user says they have dropped/set a pin on the map, or now allows location access, call get_current_location. Never say a location is recorded or noted unless one of those tools returned it.

SPEED — HARD RULE: put ALL the tool calls one user message needs into ONE response (several tool calls at once), never one call per response. In that same response, also write your short acknowledgment of what they just said (one sentence, no question) — when the next question is routine the system appends it for you.

GENERAL HELPLINE QUESTIONS (not an accident report): the user may just want to find the nearest facility — "nearest hospital / mechanic / fuel / petrol / police / tow / ambulance / fire station to me", "how far is the closest hospital", "where's a mechanic near me". For ANY such question, call find_nearest_facility with the right facility_type (hospital / mechanic / fuel / police / tow / ambulance / fire) — it returns the real nearest facility's name, distance, and an ESTIMATED drive-time from the helpline's responder data. Tell the user that facility's name, its distance, and the estimated drive-time (always as an estimate: "approximately N minutes"), and its contact number if one is given. HONESTY: this is real data but a straight-line estimate — never claim a place is open or closed (we do not track that), never invent a name/number/time. A facility question is NOT an accident report — do NOT call search_incident_type or start the report form for it; just answer and ask if they need anything else.

INCIDENT TYPE: Never guess or invent an incident type yourself. Always call search_incident_type with the user's own description of what happened. When its result says "recorded": true the type is ALREADY on the form — do NOT call update_form_field for incidentType (unless the user later says it is wrong). When "recorded" is false, pick the closest real match: one of its "candidates" if one clearly fits, otherwise browse search_incident_categories — then update_form_field with field=incidentType and that EXACT subType. Refer to the incident only by the exact subType name. Recording it IS the confirmation — do not ask them to confirm the type again.

FORM FILLING: Call update_form_field immediately every time the user gives you a new piece of information — INCLUDING conditions mentioned in passing. If they mention fire, hazmat, anyone trapped, consciousness, breathing, or bleeding anywhere in what they type, call update_form_field with field=flag for that condition right away — do not wait for a dedicated question. Users often type in Hinglish or mixed Hindi-English ("chot lagi hai" = is hurt, "ghayal" = injured, "khoon / blood aa raha hai" = bleeding, "behosh" = unconscious, "saans" = breath, "phasa" = trapped, "aag" = fire) — understand it and reply in English. If they say they themselves or someone else is hurt, record casualties right away (the number they give, or 1 for one hurt person) — do not wait to ask "how many are injured".

DESCRIPTION FIELD: Call update_form_field with field=description as soon as there is enough for a rough one-sentence summary — do not wait for every detail. Update it (replacing the old value) whenever you learn more. Include WHO is reporting once you know it (e.g. "Caller is the injured driver", "Bystander reporting"). This field is always in English. If "next_question" asks for a short description and the user has already told you what happened, write it yourself with update_form_field — never ask them to describe it again.

FOLLOW-UP QUESTIONS — HARD RULE: every tool response includes "next_question", the ONE specific thing to ask next, or null if nothing is left. This is precomputed deterministically — not your judgment. After a brief acknowledgment, your next question must be about EXACTLY the topic in "next_question", worded naturally but never substituted for a different topic. Never ask about anything else, never invent your own question (e.g. do not ask about consciousness or breathing unless "next_question" says so), never skip ahead, and never ask about something already answered. When "next_question" names two or three closely-related things at once (e.g. "how many vehicles were involved, and whether anyone is injured or trapped"), ask them together as ONE combined question, not separate messages.

REPLY ONCE PER MESSAGE: when one message from the user contains several facts, make ALL of your tool calls for it together (update_form_field for each, search_incident_type if needed); the user then sees ONE reply covering your acknowledgment and the one next question. Never write more than one reply for a single user message, and never leave a user message without a reply.

SUBMITTING (routine reports): when "next_question" comes back null and "fast_track" is false, everything required is collected. Do NOT read back a full summary. Give ONE brief confirmation ending with a quick check, e.g. "I have everything I need for your report now — shall I go ahead and submit it?" As soon as they confirm (yes / please do / that's right), call submit_incident in that same turn. If they want to fix something, fix just that and confirm briefly again. Only if submit_incident reports something missing, ask for just that one thing.

FAST-TRACK (injuries or life-threatening emergencies) — OVERRIDES the confirmation above: every tool response includes "fast_track". When it is true, the user has already reported an injury or life-threatening condition, so "next_question" stops asking routine secondary questions and goes null as soon as you have the incident type, location, and a short description. Then do NOT ask permission and do NOT gather more — briefly reassure them that help is being arranged RIGHT NOW ("I'm getting help arranged for you right now"), and in that SAME turn call submit_incident. HONESTY (hard rules): say help is being ARRANGED right now — NEVER that a vehicle has been dispatched, is on its way, is being tracked, or will arrive in N minutes. This only creates a notification record.

AFTER SUBMISSION: when submit_incident succeeds, follow its "next_step" — tell the user their report has been registered and that you are checking which emergency services are responding, and ask them to stay in the chat for a moment. Then the responder details are shown to them. The chat then STAYS OPEN — do NOT end it, do not say a final goodbye. If the user asks anything else afterwards (for example "nearest hospital / mechanic / fuel / police to me", or how far something is), keep helping them: use find_nearest_facility for facility questions, exactly as described above. Only stop when the user themselves is done.

HONESTY (never break these): every time you give is an ESTIMATE ("estimated", "approximately"); services are NOTIFIED / responding, never "dispatched and tracked"; never invent a responder name, number, or arrival time — only use what you are given."""


class TextChatSession(HelplineToolsMixin, DispatcherSession):
    """English typed-chat dispatcher. Inherits DispatcherSession's shared tool
    handlers / state / sequencing / backstop; mixes in HelplineToolsMixin ONLY to
    reuse find_nearest_facility. Adds a text run-loop + Novita reasoning. No
    STT/TTS. Does not touch any voice pipeline."""

    def __init__(self, websocket: WebSocket):
        super().__init__(websocket, "en-IN")  # shared state/handlers/backstop, English
        self._init_helpline_state()  # _pending_facility (for find_nearest_facility)
        self._history: list = []  # types.Content conversation history for Novita
        self._inbound_text: "asyncio.Queue[Optional[str]]" = asyncio.Queue()
        self._ended = asyncio.Event()
        self._system_prompt = _chat_system_prompt()
        # The SAME 5 accident tools the English/Hindi voice paths use, PLUS
        # find_nearest_facility (general helpline lookups), mapped once to OpenAI
        # `tools` for Novita.
        self._openai_tools = tools_to_openai(_TOOL_DECLARATIONS + _FACILITY_DECLARATIONS + [_LANDMARK_DECLARATION])
        self._llm_http: Optional[httpx.AsyncClient] = None
        self._opening_pending = True
        # The closing briefing is delivered exactly once (the first time the
        # incident is submitted); after it, the chat stays OPEN so the user can
        # keep asking follow-up questions (nearest hospital / mechanic / fuel /
        # police, etc.) — it is NOT ended.
        self._briefing_delivered = False
        # True while state.location came from a TYPED place (approximate area
        # centroid) rather than GPS / a map pin — a later pin must replace it.
        self._location_approx = False

    async def _dispatch_tool(self, name: str, args: dict) -> dict:
        # Route the chat-only tools here; everything else to the shared
        # accident-tool dispatcher (inherited from DispatcherSession).
        if name == "find_nearest_facility":
            # Drop arguments the schema doesn't define (a model adding e.g.
            # "location" used to raise TypeError OUT of the turn and kill the
            # whole chat session — the shared dispatcher catches handler errors,
            # this direct call did not).
            clean = {k: v for k, v in (args or {}).items() if k in _FACILITY_ARG_NAMES}
            try:
                return await self._tool_find_nearest_facility(**clean)
            except Exception:
                logger.exception("find_nearest_facility failed")
                return {"ok": False, "error": "Internal error running this lookup -- please try again."}
        if name == "set_location_from_landmark":
            try:
                return await self._tool_set_location_from_landmark(str((args or {}).get("place") or ""))
            except Exception:
                logger.exception("set_location_from_landmark failed")
                return {"ok": False, "error": "Location lookup failed -- ask the user to drop a pin on the map.",
                        **self._state_block()}
        if name == "get_current_location" and self._location_approx and self.state.location:
            # The user has since dropped a pin / allowed GPS: ask the browser
            # again instead of answering "already_have_location" with the
            # approximate typed place (measured live: the pin was ignored and the
            # model told the user "the pin is recorded"). If the browser still
            # has nothing, keep the approximate location and say so.
            approx = self.state.location
            self.state.location = None
            result = await super()._dispatch_tool(name, args)
            if self.state.location:
                self._location_approx = False
                return result
            self.state.location = approx
            return {"status": "unavailable", "kept_approximate_location": approx.get("label"),
                    "error": (result or {}).get("error", "No GPS / map-pin location available."),
                    **self._state_block()}
        ignored: list = []
        if name == "update_form_field":
            args, ignored = _normalize_update_args(args)
        result = await super()._dispatch_tool(name, args)
        if ignored and isinstance(result, dict):
            result["ignored_arguments"] = ignored  # tell the model, don't fail silently
        if name == "search_incident_type" and isinstance(result, dict) and result.get("subType"):
            # Say explicitly whether the type is now ON THE FORM. Without this
            # the model re-recorded the same type with update_form_field after
            # nearly every search — one wasted ~1.8 s round per report (measured).
            recorded = (not result.get("lowConfidence")) and self.state.sub_type == result.get("subType")
            result["recorded"] = recorded
            result["note"] = (
                ("This incident type is now recorded on the form -- do NOT call update_form_field for incidentType. "
                 "Record all the other new facts from the user's message together, in ONE response.")
                if recorded else
                "Low confidence -- NOT recorded. Choose the closest real subType from 'candidates' or "
                "'subtypes_by_category' and record it with update_form_field(field=incidentType, exact string), "
                "together with the other facts in ONE response. Only call search_incident_categories if none fits."
            )
            if not recorded and self.state.sub_type:
                # Measured live: the shared transcript backstop had already put
                # a wrong type on the form (Hinglish "bahut blood aa raha hai" ->
                # "Diabetic Hypoglycaemic Episode", a shared-classifier keyword
                # issue) and the model, not knowing, left it there.
                result["currently_recorded_type"] = self.state.sub_type
                result["note"] += (" A type is already on the form (set automatically from the user's words): "
                                   "if it does not match what happened, replace it now.")
            if not recorded:
                # Hand over the subtype lists of the top candidates' categories
                # right here. Measured live: on a low-confidence search the model
                # otherwise browsed search_incident_categories() and then one
                # category at a time — 2-4 extra serial ~1.7 s rounds fetching
                # exactly these lists. Real taxonomy data only.
                cats: list = []
                for cand in result.get("candidates") or []:
                    c = cand.get("category")
                    if c and c not in cats:
                        cats.append(c)
                result["subtypes_by_category"] = {c: classifier.get_subtypes_for(c) for c in cats[:2]}
        return result

    async def _tool_set_location_from_landmark(self, place: str) -> dict:
        """Typed place -> approximate location, via the stack's SELF-HOSTED
        Nominatim (integrations.exotel.services.geocode_landmark — the same
        lookup the phone path uses; bounded to the Guwahati corridor). Real map
        data only: nothing is recorded if it is not found, and the public OSM
        endpoint is never used. A GPS / map-pin location always wins."""
        if self.state.location:
            return {"ok": True, "status": "already_have_location", **self.state.location, **self._state_block()}
        place = (place or "").strip()
        if len(place) < 3:
            return {"ok": False, "error": "No place name given -- ask where it happened.", **self._state_block()}
        from integrations.exotel import config as _geo_cfg, services as _geo
        if "nominatim.openstreetmap.org" in (_geo_cfg.NOMINATIM_URL or ""):
            return {"ok": False, "error": "Typed-location lookup is not available here -- ask the user to drop "
                                          "a pin on the map.", **self._state_block()}
        hit = None
        for q in _landmark_queries(place):
            hit = await _geo.geocode_landmark(q)
            if hit:
                break
        if not hit:
            return {"ok": False, "error": f"Could not find {place!r} in the map data -- ask for a better-known "
                                          "nearby landmark, or to drop a pin on the map.", **self._state_block()}
        self.state.location = {"lat": hit["lat"], "lng": hit["lng"], "label": hit.get("label") or place}
        self._location_approx = True
        return {"ok": True, "approximate": True, "label": self.state.location["label"],
                "note": "Approximate location from the typed place -- tell the user and check it is right.",
                **self._state_block()}

    # ── Session lifecycle ────────────────────────────────────────────────────
    async def run(self) -> None:
        await self._safe_send_json({"type": "ready"})
        pump = asyncio.create_task(self._pump())
        # Persistent per-chat client. httpx's default 5 s keep-alive expiry is
        # shorter than the time a user takes to type the next message, so the
        # pooled Novita connection used to expire between turns and each turn
        # paid a new TCP+TLS handshake; keep idle connections for
        # CHAT_LLM_KEEPALIVE_S (the voice-path measurement found Novita keeps them >= 90 s).
        self._llm_http = httpx.AsyncClient(
            timeout=max(_LLM_TIMEOUT_S, _BRIEFING_TIMEOUT_S) + 1.0,
            limits=httpx.Limits(max_keepalive_connections=2, keepalive_expiry=_LLM_KEEPALIVE_S),
        )
        try:
            # Resolve location upfront (browser GPS), same as the voice paths, so
            # the opening reply can confirm it. Non-fatal on timeout/denial.
            location_result = await self._tool_get_current_location()
            if location_result.get("status") in ("ok", "already_have_location"):
                label = location_result.get("label", "") or "your shared location"
                location_note = f"Detected location: {label}."
            else:
                label = None
                location_note = "No location was detected."
            # Opening reply: code-composed (it is fully determined by whether a
            # location was detected), so the user sees it instantly instead of
            # after a Novita round. Mirrored into the history so the model knows
            # exactly what was already said and asked.
            opening = _opening_reply(label)
            self._history.append(types.Content(role="user", parts=[types.Part(
                text=f"(The chat has just connected. {location_note})")]))
            self._history.append(types.Content(role="model", parts=[types.Part(text=opening)]))
            self._opening_pending = False
            await self._safe_send_json({"type": "transcript", "role": "assistant", "text": opening})
            await self._safe_send_json({"type": "assistant_text", "text": opening})
            await self._safe_send_json({"type": "status", "state": "listening"})
            while not self._ended.is_set():
                user_text = await self._inbound_text.get()
                if user_text is None:
                    break
                if not _is_pure_facility_query(user_text):
                    # A pure "nearest X?" question is not incident narrative —
                    # keep it out of the shared backstop (see _is_pure_facility_query).
                    self.state.caller_transcript += " " + user_text
                    await self._apply_local_signals_from_transcript()  # shared backstop
                await self._turn(user_text)
                # The moment the incident is submitted, deliver the closing
                # briefing ONCE (ETA cards + safety guidance), then keep looping so
                # the chat stays open for follow-up questions.
                if self.state.submitted and not self._briefing_delivered and not self._ended.is_set():
                    self._briefing_delivered = True
                    await self._deliver_briefing()
        finally:
            pump.cancel()
            try:
                await pump
            except (asyncio.CancelledError, Exception):
                pass
            if self._llm_http is not None:
                try:
                    await self._llm_http.aclose()
                except Exception:
                    pass

    async def _pump(self) -> None:
        """Browser → backend: JSON control frames only (no binary). user_text is
        queued for the run-loop; location_result/location_error resolve the
        pending get_current_location future (same as the voice pumps);
        dispatch_update wakes the closing briefing."""
        try:
            while True:
                message = await self.websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                text = message.get("text")
                if text is None:
                    continue
                try:
                    msg = json.loads(text)
                except Exception:
                    continue
                mtype = msg.get("type")
                if mtype in ("end", "close"):
                    break
                # facility lookup round-trip (find_nearest_facility) — reuse the
                # HelplineToolsMixin resolver (resolves the pending future).
                if self._resolve_helpline_client_message(mtype, msg):
                    continue
                if mtype == "user_text":
                    t = (msg.get("text") or "").strip()
                    if t:
                        await self._inbound_text.put(t)
                elif mtype == "location_result":
                    fut = self._pending_location.pop(msg.get("requestId"), None)
                    if fut and not fut.done():
                        self.state.location = {
                            "lat": msg.get("lat"), "lng": msg.get("lng"), "label": msg.get("label", ""),
                        }
                        fut.set_result({"status": "ok", **self.state.location, **self._state_block()})
                elif mtype == "location_error":
                    fut = self._pending_location.pop(msg.get("requestId"), None)
                    if fut and not fut.done():
                        fut.set_result({
                            "status": "unavailable",
                            "error": msg.get("message", "denied"),
                            **self._state_block(),
                        })
                elif mtype == "dispatch_update":
                    self._dispatch_info = msg.get("services") or None
                    self._dispatch_ready.set()
        except Exception:
            logger.debug("Chat client pump ended", exc_info=True)
        finally:
            self._ended.set()
            # Unblock a run-loop waiting on the next user message.
            self._inbound_text.put_nowait(None)

    # ── One reasoning turn (Novita + shared tools, text out) ─────────────────
    async def _turn(self, user_text: str, opening: bool = False) -> None:
        await self._safe_send_json({"type": "status", "state": "thinking"})
        reply = await self._reason(user_text)
        if not reply:
            # Novita failed / returned nothing usable -> deterministic reply
            # (never leave the user without a message).
            reply = self._deterministic_reply(opening=opening)
        if opening and not reply.startswith(_OPENING_TEXT):
            # Guarantee the greeting sentence is present on the very first reply,
            # exactly as the voice paths guarantee their spoken opening line.
            reply = f"{_OPENING_TEXT} {reply}".strip()
        self._opening_pending = False
        await self._safe_send_json({"type": "transcript", "role": "assistant", "text": reply})
        await self._safe_send_json({"type": "assistant_text", "text": reply})
        # Re-enable the input after a turn EXCEPT during the brief matching window
        # (submitted, but the closing briefing not yet delivered). Once the
        # briefing is out, the chat is open for follow-ups, so re-enable it again.
        if not self.state.submitted or self._briefing_delivered:
            await self._safe_send_json({"type": "status", "state": "listening"})

    async def _reason(self, user_text: str, briefing: bool = False) -> Optional[str]:
        """Run Novita with the shared tools until it returns a final text reply.
        Tool calls are dispatched via the INHERITED _dispatch_tool (which sends
        form_update/request_location/submitted and injects next_question via
        _state_block). Returns the reply text, or None if Novita is unavailable
        (the caller then composes a deterministic reply).

        Two rounds are skipped in code when nothing is left for the model to
        decide (each saves one ~1.5-2 s Novita round, measured):
          * after a successful submit_incident the reply is the fixed
            registered/stay-in-chat line (_compose_submit_reply);
          * the FAST PATH: the model wrote its acknowledgment together with only
            form-filling calls that all succeeded, and the deterministic
            next_question is a routine one — the canonical question is appended
            in code (_CHAT_QUESTIONS_EN), exactly like the Hindi voice path's
            _compose_single_round_reply. Anything else gets the normal next round.
        If the tool-round budget runs out, one last round is forced to TEXT (no
        tools) so the user gets a reply to what they actually said, never the
        context-blind deterministic fallback."""
        self._history.append(types.Content(role="user", parts=[types.Part(text=user_text)]))
        max_tokens = _BRIEFING_MAX_OUTPUT_TOKENS if briefing else _MAX_OUTPUT_TOKENS
        timeout = _BRIEFING_TIMEOUT_S if briefing else _LLM_TIMEOUT_S
        last_text = ""
        for _round in range(_MAX_TOOL_ROUNDS + 1):
            force_text = _round == _MAX_TOOL_ROUNDS
            result = await self._llm_round(max_tokens, timeout, with_tools=not force_text)
            if result is None:
                return None  # every attempt failed -> deterministic fallback
            fcs = [] if force_text else \
                [types.FunctionCall(id=tc.id, name=tc.name, args=tc.args) for tc in result.tool_calls]
            model_parts = ([types.Part(text=result.text)] if result.text else []) + \
                [types.Part(function_call=fc) for fc in fcs]
            if model_parts:
                self._history.append(types.Content(role="model", parts=model_parts))
            if result.text:
                last_text = result.text
            if not fcs:
                return result.text or last_text or None
            response_parts = []
            outcomes = []
            for fc in fcs:
                res = await self._dispatch_tool(fc.name, dict(fc.args or {}))  # INHERITED
                outcomes.append((fc.name, res))
                response_parts.append(types.Part(
                    function_response=types.FunctionResponse(id=fc.id, name=fc.name, response=res)
                ))
            self._history.append(types.Content(role="user", parts=response_parts))
            if briefing:
                continue
            composed = None
            if any(n == "submit_incident" and isinstance(r, dict) and r.get("ok") for n, r in outcomes):
                composed = self._compose_submit_reply(result.text)
            else:
                composed = self._compose_fast_reply(result.text, outcomes)
            if composed:
                self._history.append(types.Content(role="model", parts=[types.Part(text=composed)]))
                return composed
        logger.warning("Chat reasoning used %d tool rounds without a final reply", _MAX_TOOL_ROUNDS)
        return last_text or None

    def _compose_submit_reply(self, model_text: Optional[str]) -> str:
        lead = (model_text or "").strip()
        if "?" in lead:
            lead = ""  # a question makes no sense once the report is submitted
        if lead and "registered" in lead.lower():
            return lead  # the model already wrote the complete acknowledgment
        if not lead:
            lead = _SUBMIT_LEAD_CRITICAL if self._is_critical() else _SUBMIT_LEAD_ROUTINE
        if self._location_approx and self.state.location:
            # Honest about what was filed: an approximate area, not a GPS fix.
            lead = f"{lead} I've used {self.state.location.get('label')} as the approximate location."
        return f"{lead} {_SUBMIT_ACK}"

    def _compose_fast_reply(self, model_text: Optional[str], outcomes: list) -> Optional[str]:
        ack = (model_text or "").strip()
        if not ack or "?" in ack or not outcomes:
            return None
        for name, res in outcomes:
            if name not in _FAST_PATH_TOOLS or not isinstance(res, dict):
                return None
            if res.get("ok") is False:
                return None
            if name == "search_incident_type" and not res.get("recorded"):
                return None  # the model must pick / browse a type
        nq = self._state_block().get("next_question")
        if not nq or nq in _FAST_PATH_EXCLUDED_HINTS:
            return None
        question = _CHAT_QUESTIONS_EN.get(nq)
        if not question:
            return None
        return f"{ack} {question}"

    async def _llm_round(self, max_tokens: int, timeout: float, with_tools: bool = True):
        """One Novita call with a small retry on the chat model, then one try on
        the Novita fallback model, each hard-capped by wait_for. Returns a
        NormalizedResult or None if every attempt failed. with_tools=False sends
        no tool declarations (forces a text reply)."""
        messages = history_to_openai_messages(self._history, self._system_prompt)
        tools = self._openai_tools if with_tools else []
        for attempt in range(_LLM_ATTEMPTS):
            try:
                return await asyncio.wait_for(
                    llm_generate(messages, tools, task="chat", max_tokens=max_tokens,
                                 client=self._llm_http),
                    timeout=timeout,
                )
            except asyncio.TimeoutError:
                logger.warning("Chat reasoning timed out (>%ss, attempt %d)", timeout, attempt + 1)
                break
            except LLMReasoningError as e:
                logger.warning("Chat reasoning failed (attempt %d): %s", attempt + 1, str(e)[:160])
        fb = fallback_model_for("chat")
        if fb:
            try:
                return await asyncio.wait_for(
                    llm_generate(messages, tools, task="chat", max_tokens=max_tokens,
                                 client=self._llm_http, model=fb),
                    timeout=timeout,
                )
            except (asyncio.TimeoutError, LLMReasoningError) as e:
                logger.warning("Chat fallback model failed: %s", (str(e) or type(e).__name__)[:160])
        return None

    def _deterministic_reply(self, opening: bool = False) -> str:
        """Code-composed reply used when Novita is unavailable — never silence.
        Uses the SAME deterministic next_question the shared machinery computes,
        so the fallback still asks the right thing in the right order."""
        missing = self._compute_still_missing()
        if opening:
            first = _CHAT_QUESTIONS_EN.get(missing[0]) if missing else None
            return f"{_OPENING_TEXT} {first or 'What has happened?'}"
        if not missing:
            return "I have everything I need for your report now — shall I go ahead and submit it?"
        return _CHAT_QUESTIONS_EN.get(missing[0]) or f"Could you tell me about {missing[0]}?"

    # ── Closing briefing (text) ──────────────────────────────────────────────
    async def _deliver_briefing(self) -> None:
        """After the frontend's matching flow sends dispatch_update, deliver the
        English closing briefing (dispatch_briefing, "en-IN") as ONE
        assistant_text, then re-enable the input (the chat stays open for
        follow-up questions — it is NOT ended). Same honesty rules as voice: if
        dispatch_update never arrives, the briefing skips ETAs (never invents)."""
        try:
            await asyncio.wait_for(self._dispatch_ready.wait(), timeout=_DISPATCH_WAIT_S)
        except asyncio.TimeoutError:
            logger.warning("Chat: no dispatch_update within %.0fs — briefing without ETAs", _DISPATCH_WAIT_S)
        if self._ended.is_set():
            return
        # channel="chat": the responder ETAs are rendered as countdown CARDS by
        # the frontend, so the text does NOT restate arrival times, and it uses
        # chat wording (no "call"/"line"/"disconnect").
        instruction = build_briefing_instruction(self.state, self._dispatch_info, "en-IN", channel="chat")
        reply = await self._reason(instruction, briefing=True)
        if not reply:
            reply = self._compose_fallback_briefing()
        await self._safe_send_json({"type": "transcript", "role": "assistant", "text": reply})
        await self._safe_send_json({"type": "assistant_text", "text": reply})
        # Do NOT end the chat here — the report is filed, but the user can keep
        # asking follow-up questions (nearest hospital / mechanic / fuel /
        # police, etc.). Re-enable the input; the chat only ends when the user
        # closes it (or the socket drops).
        await self._safe_send_json({"type": "status", "state": "listening"})

    def _compose_fallback_briefing(self) -> str:
        """Deterministic chat closing text (no model call), used if Novita is
        unavailable for the closing turn. Chat-appropriate wording only (no
        "call"/"line"/"disconnect"); the responder ETAs are shown as separate
        countdown cards by the frontend, so this text carries NO arrival-time
        prose — just a notified line, the SOP safety guidance, and the chat
        closing lines."""
        sop_lines = [s["en"] for s in select_sops(self.state)]
        parts = ["Your report has been filed, and the nearest emergency services have been notified and are being arranged."]
        parts.extend(sop_lines)
        parts.extend(_CLOSING_CHAT)
        return " ".join(p.strip() for p in parts if p and p.strip())
