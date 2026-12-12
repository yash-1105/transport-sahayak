import { NextResponse } from "next/server";
import { callBackendInternal } from "@/lib/server/backend";
import { rateLimit } from "@/lib/server/rateLimit";

// Tidies a voice transcript (punctuation, obvious accident-vocabulary
// misrecognitions) WITHOUT adding/removing facts or translating. The LLM call
// runs in the Python backend (Novita, task "clean" — app.py
// /internal/llm/voice-clean). Returns 503 when the LLM is unavailable; the
// client then keeps the raw transcript, exactly as before when no AI key was set.
export async function POST(req: Request) {
  const limited = rateLimit(req, "voice-clean", 20, 60_000);
  if (limited) return limited;

  const { transcript, locale } = await req.json().catch(() => ({}));
  if (!transcript || typeof transcript !== "string") {
    return NextResponse.json({ error: "Missing transcript" }, { status: 400 });
  }

  const out = await callBackendInternal<{ cleaned: string | null }>("/internal/llm/voice-clean", {
    text: transcript.slice(0, 4000),
    locale: typeof locale === "string" ? locale : null,
  });
  if (!out || !out.cleaned) return NextResponse.json({ error: "AI not configured" }, { status: 503 });
  return NextResponse.json({ cleaned: out.cleaned });
}
