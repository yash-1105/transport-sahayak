// Legacy severity endpoint — kept for backwards compatibility.
// New code should use /api/assess instead. This route is rule-based only.

import { NextRequest, NextResponse } from "next/server";
import type { SeverityLevel } from "@/lib/types";

interface SeverityRequest {
  description: string;
  vehiclesInvolved: number;
  estimatedCasualties: number;
}

interface SeverityResponse {
  severity: SeverityLevel;
  source: "RULE_BASED";
  reasoning: string;
}

function ruleBased(req: SeverityRequest): SeverityResponse {
  const { vehiclesInvolved, estimatedCasualties } = req;
  let severity: SeverityLevel = "MINOR";

  if (estimatedCasualties >= 5 || vehiclesInvolved >= 4) severity = "CRITICAL";
  else if (estimatedCasualties >= 2 || vehiclesInvolved >= 2) severity = "SERIOUS";
  else if (estimatedCasualties >= 1) severity = "MINOR";
  else severity = "UNKNOWN";

  return {
    severity,
    source: "RULE_BASED",
    reasoning: `Rule: ${vehiclesInvolved} vehicle(s), ${estimatedCasualties} estimated casualty(ies).`,
  };
}

// Self-hosted migration (2026-12): the former Gemini path let an LLM decide the
// severity level outright, which contradicts the rule-first design (an LLM must
// never override deterministic severity rules). This legacy route is now
// rule-based only; the live UI uses /api/assess (Python rule-first engine).
export async function POST(req: NextRequest) {
  const body: SeverityRequest = await req.json();
  return NextResponse.json(ruleBased(body));
}
