import { NextRequest, NextResponse } from "next/server";
import { rateLimit } from "@/lib/server/rateLimit";
import { guess } from "@/lib/incidentClassifier";
import { aiClassify } from "@/lib/aiClassify";

export async function POST(req: NextRequest) {
  const limited = rateLimit(req, "llm-guess", 30, 60_000);
  if (limited) return limited;
  const { description } = await req.json();
  if (!description || typeof description !== "string") {
    return NextResponse.json({ error: "description required" }, { status: 400 });
  }

  // Fast path: English-indexed keyword matcher.
  const local = guess(description);
  if (local.subType && !local.lowConfidence) {
    return NextResponse.json(local);
  }

  // Fallback: the keyword matcher missed or was unsure — common for Hindi /
  // Hinglish transcripts whose words don't overlap the English taxonomy. Let the
  // LLM (Novita, via the backend) map the description onto the same taxonomy.
  // Degrades to `local` when the LLM is unavailable or on any failure (never
  // fabricates a match).
  const ai = await aiClassify(description.slice(0, 2000));
  if (ai && ai.confidence >= local.confidence) {
    return NextResponse.json(ai);
  }

  return NextResponse.json(local);
}
