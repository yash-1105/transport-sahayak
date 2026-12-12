// POST: run the OpenStreetMap → Aggregator DPG responder-registry ingestion
// (src/lib/aggregator/osmSync.ts). OSM is only an ingestion source — the
// frontend reads /api/aggregator/responders, which serves what the registry
// holds. Operator-only, or the stack's own ops tooling (x-internal-token via
// deploy/ts.sh ingest-osm).

import { NextResponse } from "next/server";
import { runOsmSync } from "@/lib/aggregator/osmSync";
import { requireOperator } from "@/lib/server/auth";
import { isInternalRequest } from "@/lib/server/internal";

export async function POST(req: Request) {
  if (!isInternalRequest(req)) {
    const op = await requireOperator(req);
    if (op instanceof NextResponse) return op;
  }
  try {
    return NextResponse.json(await runOsmSync());
  } catch (e) {
    return NextResponse.json({
      ran: false,
      reason: e instanceof Error ? e.message : "sync failed",
      created: 0,
      updated: 0,
      unchanged: 0,
    });
  }
}
