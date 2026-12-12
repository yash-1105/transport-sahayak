// AI fallback for incident-type detection.
//
// The keyword matcher in incidentClassifier.ts is indexed on an English taxonomy
// with no stemming, so Hindi / Hinglish voice transcripts (and vague English)
// score zero — none of their tokens overlap the English keywords. Rather than
// hand-maintain an ever-growing Hindi→English dictionary, we let an LLM map the
// raw description (any language) onto the SAME taxonomy. The model must copy a
// subType verbatim from the list, which we then validate back to a real entry.
//
// Mirrors the existing AI-with-fallback pattern (see /api/voice-clean): if the
// backend has no Novita key or the call fails, the caller keeps the keyword
// result — nothing fake.

import { resolveSubtype, type GuessResult } from "@/lib/incidentClassifier";
import { callBackendInternal } from "@/lib/server/backend";

// Returns a GuessResult built from a validated taxonomy entry, or null when the
// AI is unavailable / unhelpful (caller falls back to the keyword guess).
// The LLM call itself runs in the Python backend (Novita, task "severity" —
// see app.py /internal/llm/classify); the model must copy a subType verbatim
// from the taxonomy and we validate it back to a real entry here.
export async function aiClassify(description: string): Promise<GuessResult | null> {
  const out = await callBackendInternal<{ subType: string | null; confidence: number | null }>(
    "/internal/llm/classify",
    { text: description },
  );
  const subTypeRaw = out && typeof out.subType === "string" ? out.subType : null;
  if (!subTypeRaw) return null;

  const resolved = resolveSubtype(subTypeRaw);
  if (!resolved) return null;

  const confidence =
    typeof out?.confidence === "number" ? Math.max(0, Math.min(1, out.confidence)) : 0.6;

  return {
    subType: resolved.subType,
    category: resolved.category,
    confidence: Math.round(confidence * 100) / 100,
    lowConfidence: confidence < 0.5,
    candidates: [{ subType: resolved.subType, category: resolved.category }],
  };
}
