// Operator-only Google Maps Platform usage report: per-API request counts,
// Route Matrix elements, errors, caps and breaker state. Counts only — no
// user data is recorded anywhere in the ledger.

import type { NextRequest } from "next/server";
import { NextResponse } from "next/server";
import { requireOperator } from "@/lib/server/auth";
import { usageSnapshot } from "@/lib/server/google/usage";

export async function GET(req: NextRequest) {
  const op = await requireOperator(req);
  if (op instanceof NextResponse) return op;
  return NextResponse.json({ usage: await usageSnapshot() }, { headers: { "cache-control": "no-store" } });
}
