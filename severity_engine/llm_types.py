"""llm_types.py — provider-neutral conversation/config containers.

The dispatchers were written against `google.genai.types` (Content / Part /
FunctionCall / FunctionResponse / GenerateContentConfig / Tool /
ThinkingConfig), but they only ever used those classes as plain data holders:
the canonical conversation history, the per-session generation settings, and
the tool-call records the fast path inspects. Reasoning itself already went
through an OpenAI-compatible adapter (`llm_reasoning.history_to_openai_messages`).

Removing every Google SDK dependency therefore only needs these small, local
stand-ins with the SAME attribute names — so the deterministic dispatcher code
(history mirroring, fast-path guards, tool dispatch) is unchanged byte-for-byte
apart from its import line. Imported as `types` by the dispatchers, exactly
where `from google.genai import types` used to be.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field, fields, replace
from typing import Any, Optional


class _Copyable:
    """`model_copy(update=...)` — the one pydantic-style method the Exotel
    phone sessions call on a config (to swap the system instruction)."""

    def model_copy(self, update: Optional[dict] = None, deep: bool = False):
        base = copy.deepcopy(self) if deep else self
        return replace(base, **(update or {}))


@dataclass
class FunctionCall(_Copyable):
    name: str = ""
    args: dict = field(default_factory=dict)
    id: Optional[str] = None


@dataclass
class FunctionResponse(_Copyable):
    name: str = ""
    response: Any = None
    id: Optional[str] = None


@dataclass
class Part(_Copyable):
    text: Optional[str] = None
    function_call: Optional[FunctionCall] = None
    function_response: Optional[FunctionResponse] = None


@dataclass
class Content(_Copyable):
    role: Optional[str] = None
    parts: list = field(default_factory=list)


@dataclass
class Tool(_Copyable):
    function_declarations: list = field(default_factory=list)


@dataclass
class ThinkingConfig(_Copyable):
    # Kept for call-site compatibility. Every Novita request is sent with
    # reasoning disabled (see llm_reasoning: reasoning_effort="none"); a budget
    # of 0 is the only value the dispatchers ever used.
    thinking_budget: int = 0


@dataclass
class GenerateContentConfig(_Copyable):
    system_instruction: Optional[str] = None
    tools: list = field(default_factory=list)
    temperature: Optional[float] = None
    max_output_tokens: Optional[int] = None
    thinking_config: Optional[ThinkingConfig] = None


__all__ = [f.__name__ for f in (FunctionCall, FunctionResponse, Part, Content, Tool,
                                ThinkingConfig, GenerateContentConfig)]
del fields
