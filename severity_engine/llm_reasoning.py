"""llm_reasoning.py — the ONE LLM transport for the whole backend: Novita's
OpenAI-compatible chat-completions API (`NOVITA_BASE_URL`, `NOVITA_API_KEY`).

Novita is the sole reasoning provider. There is deliberately NO other provider
(no Google/Gemini/Vertex, no Anthropic) and no cross-provider fallback: a failed
call raises `LLMReasoningError`, and every caller already has a deterministic,
honest degradation path (the dispatchers' code-composed replies / apology line,
the severity engine's rules-only result).

Per-task model selection (benchmarked — see docs/MODEL_SELECTION.md) is
configurable through env vars; each task may also name a *Novita* fallback model
that is tried once when the primary model errors or times out:

    task          env var                     used by
    ----          -------                     -------
    voice_hi      NOVITA_MODEL_VOICE_HI       Hindi voice dispatcher (+ Exotel hi-IN)
    voice_en      NOVITA_MODEL_VOICE_EN       English voice dispatcher (+ Exotel en-IN)
    voice_as      NOVITA_MODEL_VOICE_AS       Assamese voice dispatcher (+ Exotel as-IN)
    chat          NOVITA_MODEL_CHAT           /ws/chat text chatbot
    severity      NOVITA_MODEL_SEVERITY       severity-engine taxonomy escalation
    extract       NOVITA_MODEL_EXTRACT        severity-engine hazard-signal extraction
    fallback      NOVITA_FALLBACK_MODEL[_<TASK>]  one retry on a different (cross-vendor) Novita model

Latency: every request is sent with extended reasoning disabled
(`reasoning_effort: "none"`, verified to yield 0 reasoning tokens on every
shortlisted model) — a live call cannot afford hidden thinking time.

Format mapping (unchanged from the previous adapter, so the dispatchers'
deterministic flow is untouched):
  - tools_to_openai()              : the shared function-declaration DICTS ->
                                     OpenAI `tools` (Schema TYPE enum casing only).
  - history_to_openai_messages()   : the dispatcher's canonical `llm_types.Content`
                                     history -> OpenAI `messages`.
  - llm_generate()                 : one STREAMING completion, aggregated into a
                                     NormalizedResult whose tool_calls have the same
                                     shape (name + dict args + id) the tool handlers,
                                     fast-path guards and history mirroring expect.
  - llm_json()                     : one small JSON-only completion (severity engine).

Usage monitoring: every call records model, token usage, time-to-first-token
and total latency into an in-process ledger (`usage_snapshot()`, served on the
backend's internal /metrics/llm endpoint) and logs one INFO line WITHOUT any
prompt or completion text (no PII in logs).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from typing import Optional

import httpx

logger = logging.getLogger("llm_reasoning")

_BASE_URL = os.environ.get("NOVITA_BASE_URL", "https://api.novita.ai/openai").rstrip("/")
_CHAT_URL = os.environ.get("NOVITA_CHAT_URL") or f"{_BASE_URL}/chat/completions"
_REASONING_EFFORT = os.environ.get("NOVITA_REASONING_EFFORT", "none")
_DEFAULT_TIMEOUT_S = float(os.environ.get("NOVITA_TIMEOUT_S", "8"))
_TEMPERATURE = float(os.environ.get("NOVITA_TEMPERATURE", "0.4"))

# Benchmarked defaults (2026-12, see docs/MODEL_SELECTION.md).
#   * Voice (hi/en/as): glm-5.3-flash — 24/24 intents routed correctly in the
#     REAL dispatcher pipeline (two live runs) with the lowest, most stable
#     latency (per-call median 1.59s, p90 2.17s, no timeouts). Its raw single-
#     turn flag/count misses in the offline benchmark are exactly what the
#     deterministic transcript backstop + gated submit already cover.
#   * Chat: hy4-flash — best raw multi-turn tool accuracy (88%, zero errors);
#     typed chat tolerates its slower/variable prefill (TTFT 1.6-3s on ~9k-token
#     prompts, one >6s outlier observed).
#   * Severity / extraction JSON: glm-5.3-flash — 100% schema-valid, fastest.
# Each task's FALLBACK is a different vendor's model, tried once if the primary
# fails (independent failure domains). Override any of them via env.
_DEFAULT_MODELS = {
    "voice_hi": "zai-org/glm-5.3-flash",
    "voice_en": "zai-org/glm-5.3-flash",
    "voice_as": "zai-org/glm-5.3-flash",
    "chat": "tencent/hy4-flash",
    "severity": "zai-org/glm-5.3-flash",
    "extract": "zai-org/glm-5.3-flash",
    "clean": "zai-org/glm-5.3-flash",      # /api/voice-clean transcript tidy-up
}
_DEFAULT_FALLBACKS = {
    "voice_hi": "tencent/hy4-flash",
    "voice_en": "tencent/hy4-flash",
    "voice_as": "tencent/hy4-flash",
    "chat": "zai-org/glm-5.3-flash",
    "severity": "deepseek/deepseek-v4.1-flash",
    "extract": "deepseek/deepseek-v4.1-flash",
    "clean": "deepseek/deepseek-v4.1-flash",
}
_TASK_ENV = {
    "voice_hi": "NOVITA_MODEL_VOICE_HI",
    "voice_en": "NOVITA_MODEL_VOICE_EN",
    "voice_as": "NOVITA_MODEL_VOICE_AS",
    "chat": "NOVITA_MODEL_CHAT",
    "severity": "NOVITA_MODEL_SEVERITY",
    "extract": "NOVITA_MODEL_EXTRACT",
    "clean": "NOVITA_MODEL_CLEAN",
}


class LLMReasoningError(RuntimeError):
    """Any Novita failure (transport, HTTP, empty, malformed tool call)."""


class LLMCredentialsError(LLMReasoningError):
    """NOVITA_API_KEY is not configured."""


def model_for(task: str) -> str:
    env = _TASK_ENV.get(task)
    return (os.environ.get(env) if env else None) or _DEFAULT_MODELS.get(task) or _DEFAULT_MODELS["chat"]


def fallback_model_for(task: str) -> Optional[str]:
    """The Novita model to try once if the task's primary model fails, or None
    when switched off / identical to the primary (no point retrying the same
    model). Precedence: NOVITA_FALLBACK_MODEL_<TASK> > NOVITA_FALLBACK_MODEL >
    the benchmarked per-task default."""
    env = _TASK_ENV.get(task)
    per_task = os.environ.get(env.replace("NOVITA_MODEL_", "NOVITA_FALLBACK_MODEL_")) if env else None
    fb = (per_task if per_task is not None else os.environ.get("NOVITA_FALLBACK_MODEL",
          _DEFAULT_FALLBACKS.get(task, _DEFAULT_FALLBACKS["chat"]))).strip()
    if not fb or fb.lower() in ("none", "off", "false") or fb == model_for(task):
        return None
    return fb


def is_configured() -> bool:
    return bool(os.environ.get("NOVITA_API_KEY"))


def _api_key() -> str:
    k = os.environ.get("NOVITA_API_KEY")
    if not k:
        raise LLMCredentialsError("NOVITA_API_KEY is not set")
    return k


# ── Usage ledger (token + latency monitoring) ─────────────────────────────────
_ledger_lock = threading.Lock()
_ledger: dict = {}


def _record(task: str, model: str, *, ok: bool, prompt_tokens: int = 0, completion_tokens: int = 0,
            ttft: Optional[float] = None, total: float = 0.0) -> None:
    with _ledger_lock:
        e = _ledger.setdefault(f"{task}|{model}", {
            "task": task, "model": model, "calls": 0, "errors": 0,
            "prompt_tokens": 0, "completion_tokens": 0,
            "ttft_ms_sum": 0.0, "ttft_n": 0, "latency_ms_sum": 0.0, "latency_ms_max": 0.0,
        })
        e["calls"] += 1
        if not ok:
            e["errors"] += 1
        e["prompt_tokens"] += int(prompt_tokens or 0)
        e["completion_tokens"] += int(completion_tokens or 0)
        if ttft is not None:
            e["ttft_ms_sum"] += ttft * 1000
            e["ttft_n"] += 1
        e["latency_ms_sum"] += total * 1000
        e["latency_ms_max"] = max(e["latency_ms_max"], total * 1000)
    logger.info("[llm] task=%s model=%s ok=%s prompt_tokens=%s completion_tokens=%s ttft_ms=%s total_ms=%.0f",
                task, model, ok, prompt_tokens, completion_tokens,
                f"{ttft * 1000:.0f}" if ttft is not None else "-", total * 1000)


def usage_snapshot() -> list:
    """Aggregated per (task, model) usage since process start — no content."""
    with _ledger_lock:
        out = []
        for e in _ledger.values():
            out.append({
                "task": e["task"], "model": e["model"], "calls": e["calls"], "errors": e["errors"],
                "prompt_tokens": e["prompt_tokens"], "completion_tokens": e["completion_tokens"],
                "avg_ttft_ms": round(e["ttft_ms_sum"] / e["ttft_n"]) if e["ttft_n"] else None,
                "avg_latency_ms": round(e["latency_ms_sum"] / e["calls"]) if e["calls"] else None,
                "max_latency_ms": round(e["latency_ms_max"]),
            })
        return sorted(out, key=lambda x: (x["task"], x["model"]))


# ── Function-declaration dicts -> OpenAI tools ────────────────────────────────
_TYPE_MAP = {
    "OBJECT": "object", "STRING": "string", "NUMBER": "number",
    "INTEGER": "integer", "BOOLEAN": "boolean", "ARRAY": "array",
}


def _schema_to_jsonschema(schema):
    """Recursively lower-case the declarations' TYPE enum (OBJECT->object, ...);
    everything else (properties/required/enum/items/description) is already
    JSON-Schema-shaped in the shared declarations."""
    if not isinstance(schema, dict):
        return schema
    out = {}
    for k, v in schema.items():
        if k == "type" and isinstance(v, str):
            out[k] = _TYPE_MAP.get(v, v.lower())
        elif k == "properties" and isinstance(v, dict):
            out[k] = {pk: _schema_to_jsonschema(pv) for pk, pv in v.items()}
        elif k == "items":
            out[k] = _schema_to_jsonschema(v)
        else:
            out[k] = v
    return out


def tools_to_openai(declarations: list) -> list:
    """Map the shared function-declaration DICTS to OpenAI `tools`."""
    tools = []
    for d in declarations:
        params = d.get("parameters") or {"type": "object", "properties": {}}
        tools.append({
            "type": "function",
            "function": {
                "name": d["name"],
                "description": d.get("description", ""),
                "parameters": _schema_to_jsonschema(params),
            },
        })
    return tools


# ── llm_types.Content history -> OpenAI messages ──────────────────────────────
def _response_payload(fr) -> dict:
    resp = getattr(fr, "response", None)
    if isinstance(resp, dict):
        return resp
    return {"result": resp} if resp is not None else {}


def history_to_openai_messages(history: list, system_prompt: str) -> list:
    """Translate the dispatcher's canonical history into OpenAI `messages`. The
    history uses role "user" for both caller text and tool RESULTS, so a Content
    carrying function_response parts becomes OpenAI `tool` messages (ids
    preserved so they match the assistant tool_calls); role "model" ->
    "assistant" (+ tool_calls)."""
    msgs: list = [{"role": "system", "content": system_prompt}]
    for content in history:
        role = getattr(content, "role", None)
        parts = getattr(content, "parts", None) or []
        texts, tool_calls, tool_results = [], [], []
        for p in parts:
            if getattr(p, "text", None):
                texts.append(p.text)
            if getattr(p, "function_call", None):
                tool_calls.append(p.function_call)
            if getattr(p, "function_response", None):
                tool_results.append(p.function_response)
        if tool_results:
            for fr in tool_results:
                msgs.append({
                    "role": "tool",
                    "tool_call_id": getattr(fr, "id", None) or getattr(fr, "name", "") or "call_0",
                    "content": json.dumps(_response_payload(fr), ensure_ascii=False, default=str),
                })
        elif role == "model":
            m: dict = {"role": "assistant", "content": " ".join(texts) or None}
            if tool_calls:
                m["tool_calls"] = [{
                    "id": getattr(fc, "id", None) or f"call_{i}",
                    "type": "function",
                    "function": {
                        "name": fc.name,
                        "arguments": json.dumps(dict(getattr(fc, "args", None) or {}), ensure_ascii=False, default=str),
                    },
                } for i, fc in enumerate(tool_calls)]
            msgs.append(m)
        else:
            msgs.append({"role": "user", "content": " ".join(texts)})
    return msgs


# ── Normalized result ─────────────────────────────────────────────────────────
class NormalizedToolCall:
    __slots__ = ("id", "name", "args")

    def __init__(self, id: Optional[str], name: str, args: dict):
        self.id = id
        self.name = name
        self.args = args


class NormalizedResult:
    def __init__(self, text: str, tool_calls: list, reasoning_tokens: int = 0, *, model: str = "",
                 ttft: Optional[float] = None, latency: float = 0.0, usage: Optional[dict] = None):
        self.text = text
        self.tool_calls = tool_calls
        self.reasoning_tokens = reasoning_tokens
        self.model = model
        self.ttft = ttft
        self.latency = latency
        self.usage = usage or {}

    @property
    def ok(self) -> bool:
        return bool(self.text or self.tool_calls)


def _strip_think(text: str) -> str:
    """Some models inline a <think>…</think> block even with reasoning off —
    never let it reach TTS or the chat."""
    if "<think>" in text:
        import re
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
        text = text.split("<think>")[0]
    return text.strip()


_DRAIN_AFTER_DONE_S = float(os.environ.get("NOVITA_DRAIN_AFTER_DONE_S", "0.25"))


async def _drain_after_done(lines) -> None:
    """Consume whatever follows `data: [DONE]` (normally nothing but the
    chunked-encoding terminator) so the keep-alive connection returns to the
    pool. Never raises; gives up after _DRAIN_AFTER_DONE_S (the connection is
    then simply discarded, exactly as before)."""
    async def _rest():
        async for _ in lines:
            pass
    try:
        await asyncio.wait_for(_rest(), timeout=_DRAIN_AFTER_DONE_S)
    except Exception:
        pass


def voice_http_client(timeout: float) -> httpx.AsyncClient:
    """The persistent per-call-session Novita client used by the voice
    dispatchers. httpx's default keepalive_expiry is 5 s, but a voice turn
    (caller speaks + agent speaks) is almost always longer than that, so the
    pooled connection used to expire between EVERY turn and each turn paid a
    new TCP+TLS handshake. Novita's edge was measured (2026-12) to keep idle
    connections open for >= 90 s, so keep them that long; a connection the
    server closed meanwhile is detected by httpcore on checkout, and a failure
    mid-request is covered by the dispatcher's existing retry/fallback."""
    return httpx.AsyncClient(
        timeout=timeout,
        limits=httpx.Limits(max_keepalive_connections=4,
                            keepalive_expiry=float(os.environ.get("VOICE_LLM_KEEPALIVE_S", "90"))),
    )


async def llm_generate(messages: list, tools: list, *, task: str = "chat", max_tokens: int = 300,
                       temperature: Optional[float] = None, timeout: Optional[float] = None,
                       client: Optional[httpx.AsyncClient] = None, model: Optional[str] = None) -> NormalizedResult:
    """One streaming Novita chat completion, aggregated + parsed. Raises
    LLMReasoningError on transport/HTTP/empty/malformed output so the caller can
    retry on the fallback model or degrade deterministically. `client` is
    injectable (persistent keep-alive connection per call session / offline
    tests); `model` overrides the task's configured model."""
    model = model or model_for(task)
    body = {
        "model": model,
        "messages": messages,
        "stream": True,
        "stream_options": {"include_usage": True},
        "temperature": _TEMPERATURE if temperature is None else temperature,
        "max_tokens": max_tokens,
    }
    if _REASONING_EFFORT:
        body["reasoning_effort"] = _REASONING_EFFORT
    if tools:
        body["tools"] = tools
    headers = {"Authorization": f"Bearer {_api_key()}", "Content-Type": "application/json"}

    content_parts: list = []
    tc_acc: dict = {}
    reasoning_tokens = 0
    usage: dict = {}
    t0 = time.monotonic()
    ttft: Optional[float] = None
    own = client is None
    c = client or httpx.AsyncClient(timeout=timeout or _DEFAULT_TIMEOUT_S)
    try:
        async with c.stream("POST", _CHAT_URL, headers=headers, json=body) as r:
            if r.status_code != 200:
                detail = (await r.aread())[:200]
                raise LLMReasoningError(f"HTTP {r.status_code}: {detail!r}")
            lines = r.aiter_lines()
            async for line in lines:
                if not line or not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    # Read the (already in-flight) end of the HTTP body before
                    # leaving the `async with`: closing a response that was not
                    # read to EOF makes httpcore DISCARD the connection, so every
                    # call paid a fresh TCP+TLS handshake even on a persistent
                    # per-session client (measured live 2026-12: 100% of voice
                    # calls opened a new connection). Bounded so a server that
                    # holds the stream open can never add more than this.
                    await _drain_after_done(lines)
                    break
                try:
                    d = json.loads(payload)
                except Exception:
                    continue
                if d.get("usage"):
                    usage = d["usage"] or {}
                    details = usage.get("completion_tokens_details") or {}
                    reasoning_tokens = details.get("reasoning_tokens") or reasoning_tokens
                choice = (d.get("choices") or [{}])[0]
                delta = choice.get("delta") or {}
                if ttft is None and (delta.get("content") or delta.get("tool_calls")):
                    ttft = time.monotonic() - t0
                if delta.get("content"):
                    content_parts.append(delta["content"])
                for tc in (delta.get("tool_calls") or []):
                    idx = tc.get("index", 0)
                    slot = tc_acc.setdefault(idx, {"id": None, "name": None, "args": ""})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["name"] = fn["name"]
                    if fn.get("arguments"):
                        slot["args"] += fn["arguments"]
    except LLMReasoningError:
        _record(task, model, ok=False, total=time.monotonic() - t0)
        raise
    except Exception as e:
        _record(task, model, ok=False, total=time.monotonic() - t0)
        raise LLMReasoningError(f"stream failed: {type(e).__name__}: {e}") from e
    finally:
        if own:
            await c.aclose()

    tool_calls = []
    try:
        for idx in sorted(tc_acc):
            slot = tc_acc[idx]
            if not slot["name"]:
                continue
            raw = slot["args"].strip()
            if not raw:
                args = {}
            else:
                try:
                    # raw_decode parses the FIRST valid JSON object and ignores
                    # trailing data (some servers stream a no-arg tool's "{}"
                    # twice). Genuinely truncated JSON still raises.
                    args, _ = json.JSONDecoder().raw_decode(raw)
                except Exception as e:
                    raise LLMReasoningError(f"malformed tool arguments for {slot['name']}: {e}")
            if not isinstance(args, dict):
                raise LLMReasoningError(f"tool arguments for {slot['name']} were not an object")
            tool_calls.append(NormalizedToolCall(slot["id"] or f"call_{idx}", slot["name"], args))
    except LLMReasoningError:
        _record(task, model, ok=False, total=time.monotonic() - t0)
        raise

    total = time.monotonic() - t0
    result = NormalizedResult(_strip_think("".join(content_parts)), tool_calls, reasoning_tokens,
                              model=model, ttft=ttft, latency=total, usage=usage)
    _record(task, model, ok=result.ok, prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0), ttft=ttft, total=total)
    if not result.ok:
        raise LLMReasoningError("empty response (no content, no tool calls)")
    return result


def _extract_json_object(text: str) -> Optional[dict]:
    text = (text or "").strip().replace("```json", "").replace("```", "").strip()
    try:
        v = json.loads(text)
        return v if isinstance(v, dict) else None
    except Exception:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            v = json.loads(text[start:end + 1])
            return v if isinstance(v, dict) else None
        except Exception:
            return None
    return None


def llm_json(prompt: str, *, task: str, max_tokens: int = 150, timeout: float = 5.0,
             system: Optional[str] = None) -> Optional[dict]:
    """Synchronous, JSON-only completion for the severity engine (which runs in
    FastAPI's threadpool). Primary model, then ONE try on the Novita fallback
    model. Returns a dict, or None on any failure — never raises, never
    fabricates (callers treat None as 'no bonus signal')."""
    if not is_configured():
        return None
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    for model in [m for m in (model_for(task), fallback_model_for(task)) if m]:
        body = {"model": model, "messages": msgs, "max_tokens": max_tokens, "temperature": 0,
                "response_format": {"type": "json_object"}}
        if _REASONING_EFFORT:
            body["reasoning_effort"] = _REASONING_EFFORT
        t0 = time.monotonic()
        try:
            r = httpx.post(_CHAT_URL, json=body, timeout=timeout,
                           headers={"Authorization": f"Bearer {_api_key()}", "Content-Type": "application/json"})
            total = time.monotonic() - t0
            if r.status_code != 200:
                _record(task, model, ok=False, total=total)
                logger.warning("[llm] %s HTTP %s on %s", task, r.status_code, model)
                continue
            d = r.json()
            usage = d.get("usage") or {}
            text = (((d.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
            parsed = _extract_json_object(_strip_think(text))
            _record(task, model, ok=parsed is not None, prompt_tokens=usage.get("prompt_tokens", 0),
                    completion_tokens=usage.get("completion_tokens", 0), total=total)
            if parsed is not None:
                return parsed
        except Exception as e:
            _record(task, model, ok=False, total=time.monotonic() - t0)
            logger.warning("[llm] %s call failed on %s: %s", task, model, type(e).__name__)
    return None


def health_check(timeout: float = 8.0) -> tuple:
    """Diagnostic: one trivial call -> (ok, detail). Never includes the key."""
    if not is_configured():
        return False, "NOVITA_API_KEY not set"
    res = llm_json('Reply with only this exact JSON: {"ok": true}', task="severity", max_tokens=20, timeout=timeout)
    return (bool(res and res.get("ok")), res if res else "no valid JSON response")
