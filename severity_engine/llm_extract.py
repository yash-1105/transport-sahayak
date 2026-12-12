"""llm_extract.py — OPTIONAL taxonomy escalation + hazard-signal extraction on
Novita (replaces the former gemini_client.py, self-hosted migration 2026-12).

Both functions read free text only; NEITHER ever computes severity or picks
agencies — that stays 100% rule-based in severity.py / dispatch.py. Both
degrade gracefully: no NOVITA_API_KEY, a timeout, an HTTP error, or output that
fails schema validation all return None, and the caller proceeds with whatever
it already had (client-provided signals, local extraction, best rules
candidate) — never fabricates, never blocks.

Schema validation is strict: the model's JSON is accepted only if every key has
the expected type; booleans must be real booleans and counts non-negative
integers within a sane bound. A subType is accepted only if it is one of the
offered candidates (or, with no candidates, a category from the real list).
"""
from __future__ import annotations

import json
from typing import Optional

from .llm_reasoning import llm_json

_BOOL_KEYS = ("fire", "hazmat", "roadBlocked", "entrapment", "vulnerableVictim")
_INT_KEYS = ("estimatedCasualties", "estimatedVehiclesInvolved")
_MAX_COUNT = 500  # anything above is treated as a parse error, not a fact


def classify_with_llm(description: str, candidates: list, all_categories: list) -> Optional[dict]:
    """Returns {'subType':..., 'category':...} (subType chosen from the
    candidates) or {'category': ...} when there were no candidates; None on
    any failure or invalid answer."""
    if not (description or "").strip():
        return None
    if candidates:
        shortlist = [{"category": c["category"], "subType": c["subType"]} for c in candidates]
        prompt = (
            "Pick the single best matching option for this road-incident description. "
            "The description may be in English, Hindi, Assamese or a mix. "
            "Reply with ONLY JSON: {\"subType\":\"...\",\"category\":\"...\"} chosen exactly "
            "from the options. No other text.\n"
            f"Options: {json.dumps(shortlist, ensure_ascii=False)}\nDescription: {description[:400]}"
        )
        out = llm_json(prompt, task="severity", max_tokens=80, timeout=4.0)
        if not out:
            return None
        allowed = {(c["subType"], c["category"]) for c in shortlist}
        sub, cat = out.get("subType"), out.get("category")
        if not isinstance(sub, str):
            return None
        for s_, c_ in allowed:
            if s_ == sub:
                return {"subType": s_, "category": c_}
        return None
    prompt = (
        "Classify this road-incident description into one category from the list. "
        "Reply with ONLY JSON: {\"category\":\"...\"}. No other text.\n"
        f"Categories: {json.dumps(all_categories, ensure_ascii=False)}\n"
        f"Description: {description[:400]}"
    )
    out = llm_json(prompt, task="severity", max_tokens=60, timeout=4.0)
    cat = out.get("category") if out else None
    return {"category": cat} if isinstance(cat, str) and cat in all_categories else None


def validate_hazard_signals(data) -> Optional[dict]:
    """Strict schema check for extract_hazard_signals' output. Returns a clean
    dict with exactly the expected keys, or None if anything is malformed."""
    if not isinstance(data, dict):
        return None
    clean: dict = {}
    for k in _BOOL_KEYS:
        v = data.get(k, False)
        if not isinstance(v, bool):
            return None
        clean[k] = v
    for k in _INT_KEYS:
        v = data.get(k)
        if v is None:
            clean[k] = None
            continue
        if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > _MAX_COUNT:
            return None
        clean[k] = v or None  # 0 carries no information for the OR-merge
    return clean


def extract_hazard_signals(description: str) -> Optional[dict]:
    """Extract hazard/casualty signals explicitly stated in the text. The
    engine only ever ORs these into what it already has (never downgrades)."""
    if not (description or "").strip():
        return None
    prompt = (
        "Read this road-incident description (English, Hindi, Assamese or mixed) and extract ONLY "
        "facts explicitly stated in the text — never guess, infer beyond what's written, or assume "
        "worst case. A negated statement (e.g. 'no fire', 'आग नहीं लगी') is false. "
        "Reply with ONLY this JSON shape, no other text, no markdown fences:\n"
        '{"fire": bool, "hazmat": bool, "roadBlocked": bool, "entrapment": bool, '
        '"vulnerableVictim": bool, "estimatedCasualties": int_or_null, '
        '"estimatedVehiclesInvolved": int_or_null}\n'
        f"Description: {description[:600]}"
    )
    return validate_hazard_signals(llm_json(prompt, task="extract", max_tokens=150, timeout=5.0))
