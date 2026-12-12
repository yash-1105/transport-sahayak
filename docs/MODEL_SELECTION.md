# Novita model selection (self-hosted migration, 2026-12)

Novita (`https://api.novita.ai/openai`, OpenAI-compatible) is the **only** LLM
provider. There is no Google, Anthropic or other fallback — a failed Novita call
falls back to a *second Novita model*, and if that fails, to the existing
deterministic behaviour (rule-based severity, keyword classifier, scripted
dispatcher lines). Nothing is fabricated on failure.

## Selected models

| Task (env var) | Primary | Fallback |
|---|---|---|
| Hindi voicebot reasoning (`NOVITA_MODEL_VOICE_HI`) | `zai-org/glm-5.3-flash` | `tencent/hy4-flash` |
| English voicebot reasoning (`NOVITA_MODEL_VOICE_EN`) | `zai-org/glm-5.3-flash` | `tencent/hy4-flash` |
| Assamese voicebot reasoning (`NOVITA_MODEL_VOICE_AS`) | `zai-org/glm-5.3-flash` | `tencent/hy4-flash` |
| Text chatbot `/ws/chat` (`NOVITA_MODEL_CHAT`) | `tencent/hy4-flash` | `zai-org/glm-5.3-flash` |
| Severity / incident-type classification (`NOVITA_MODEL_SEVERITY`) | `zai-org/glm-5.3-flash` | `deepseek/deepseek-v4.1-flash` |
| Hazard-signal extraction (`NOVITA_MODEL_EXTRACT`) | `zai-org/glm-5.3-flash` | `deepseek/deepseek-v4.1-flash` |
| Transcript cleaning (`NOVITA_MODEL_CLEAN`) | `zai-org/glm-5.3-flash` | `deepseek/deepseek-v4.1-flash` |

Override any of them per task with the env var shown (fallbacks:
`NOVITA_FALLBACK_MODEL_<TASK>` or the global `NOVITA_FALLBACK_MODEL`). All
calls send `reasoning_effort: "none"` (`NOVITA_REASONING_EFFORT`), stream, have
per-call timeouts (`VOICE_LLM_TIMEOUT_S`, `CHAT_LLM_TIMEOUT_S`, …) and bounded
attempts (`VOICE_LLM_ATTEMPTS`, `CHAT_LLM_ATTEMPTS`). Every call is recorded in
an in-process usage ledger (tokens, TTFT, latency, model, fallback, errors) —
see `GET /metrics/llm` on the backend (internal network only).

## Method

1. Pulled the authenticated catalogue (`GET /openai/v1/models`, 2026-12-12) and
   shortlisted current low-latency models advertising function calling and a
   large context: `zai-org/glm-5.3-flash`, `tencent/hy4-flash`,
   `deepseek/deepseek-v4.1-flash` (+ `-1017`), `qwen/qwen3.8-flash`,
   `qwen/qwen4-35b-a3b`, `xiaomimimo/mimo-v2.6-flash`. Qwen 3.8 Flash was
   evaluated, not assumed.
2. Benchmarked each with **the production prompts and tool schemas**
   (dispatcher system prompts for HI/EN/AS, the 5 dispatcher tools, the chat
   prompt, the severity/extract/clean JSON prompts) over synthetic Transport
   Sahayak cases: Hindi/English/Assamese and code-mixed callers, multi-turn
   histories, vehicle-pair collisions, injury-only answers (must not set a type),
   negations ("आग नहीं लगी"), confirmation/submit turns, facility questions,
   JSON extraction/classification. 2 repetitions per case. Scoring checked the
   expected tool calls/arguments, forbidden calls, reply language and JSON
   validity. Harness: `transport-sahayak-bench/bench.py` (kept outside the repo
   with its raw results).
3. Re-ran the strongest candidates (round 2), then validated the winners
   end-to-end through the real dispatcher code with
   `scripts/verify_helpline_routing.py all` (live Novita, real tool execution).

## Results

Round 1 (all shortlisted models, 60 scored calls each):

| Model | Pass | TTFT p50 | Total p50 | API errors |
|---|---|---|---|---|
| tencent/hy4-flash | 49/60 | 1.87 s | 2.00 s | 0 |
| deepseek/deepseek-v4.1-flash | 43/60 | 0.97 s | 1.30 s | 0 |
| zai-org/glm-5.3-flash | 42/60 | 1.26 s | 1.44 s | 0 |
| xiaomimimo/mimo-v2.6-flash | 35/60 | 1.74 s | 2.80 s | 0 |
| deepseek/deepseek-v4.1-flash-1017 | 34/60 | 0.71 s | 0.82 s | 10 |
| qwen/qwen3.8-flash | 30/60 | 1.14 s | 1.47 s | 0 |
| qwen/qwen4-35b-a3b | 19/60 | 1.00 s | 1.47 s | 12 |

Round 2 (prompt/scoring fixes, top 4):

| Model | Tool-calling | Reply | Extract | Classify | Language OK | TTFT p50 | Total p50 / p90 |
|---|---|---|---|---|---|---|---|
| tencent/hy4-flash | 36/42 | 6/6 | 8/8 | 4/4 | 17/17 | 1.59 s | 1.83 / 2.79 s |
| zai-org/glm-5.3-flash | 30/42 | 6/6 | 8/8 | 4/4 | 23/24 | 1.10 s | 1.30 / 2.29 s |
| deepseek/deepseek-v4.1-flash | 28/42 | 6/6 | 8/8 | 4/4 | 20/25 | 0.94 s | 1.28 / 1.70 s |
| deepseek/deepseek-v4.1-flash-1017 | 18/28 | 3/3 | 4/4 | 2/2 | 11/11 | 0.67 s | 0.69 / 1.04 s (23 API errors) |

End-to-end through the real dispatcher code (`verify_helpline_routing.py all`,
12 scripted HI/EN/AS calls per run):

* hy4-flash as voice primary: 12/12 routed, but per-call TTFT 1.6–3 s on the
  ~9k-token dispatcher prompt and one >6 s primary timeout → fallback.
* **glm-5.3-flash as voice primary: 24/24 (2 runs), per-call median 1.59 s,
  p90 2.17 s, no timeouts**, natural Hindi/English/Assamese replies.

## Rationale

* **Voice (all three languages) → glm-5.3-flash.** In a voice call every
  second of reasoning is dead air; glm was ~0.5 s faster at the median than
  hy4 and never timed out end-to-end, while its standalone tool-calling misses
  are covered by the dispatcher's existing deterministic machinery (transcript
  backstop, vehicle-pair overrides, `next_question` sequencing, hard-gated
  `submit_incident`) — the full-pipeline run passed 24/24. hy4 is the fallback
  (best raw tool accuracy).
* **Text chat → hy4-flash.** Highest tool-calling accuracy and perfect reply
  language; typing users tolerate ~0.5 s more latency.
* **Severity / extraction / cleaning → glm-5.3-flash**, fallback
  deepseek-v4.1-flash: both 100 % valid schema-conforming JSON; glm has the
  better language handling, deepseek the lower latency. The LLM output is only
  ever *advisory input* to the rule-first engine (validated against the
  taxonomy/schema; it can never lower a rule-derived severity or choose
  dispatch actions).
* Rejected: qwen3.8-flash (30/60, weak tool selection in Hindi), qwen4-35b and
  deepseek-…-1017 (API errors), mimo-v2.6-flash (slowest, 35/60).

## Cost (Novita catalogue prices, USD per million tokens)

| Model | Input | Output |
|---|---|---|
| tencent/hy4-flash | 0.07 | 0.281 |
| zai-org/glm-5.3-flash | 0.15 | 0.50 |
| deepseek/deepseek-v4.1-flash | 0.30 | 1.20 |

(Catalogue lists prices in units of 0.0001 USD per million tokens.) A
dispatcher turn is ~9k prompt tokens, mostly cache-hit on Novita
(`cached_tokens` ≈ 8.7k observed), plus ~100 completion tokens.
