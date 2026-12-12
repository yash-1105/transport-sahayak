// Drive-time matrix (N origins → 1 destination) from the routing provider
// (src/lib/server/routing.ts — self-hosted OSRM today: road-network estimates,
// NO live traffic). Response shape is unchanged from the Google Routes era:
//   { results: [{ originIndex, distanceMeters, durationSec }], source, trafficAware }
// source "no_key" (no provider configured) → caller ranks by straight line.

import { NextRequest, NextResponse } from "next/server";
import { rateLimit } from "@/lib/server/rateLimit";
import { getRoutingProvider, validLatLng, type LatLng } from "@/lib/server/routing";

export type { MatrixResult } from "@/lib/server/routing";

export async function POST(req: NextRequest) {
  const limited = rateLimit(req, "routing", 60, 60_000);
  if (limited) return limited;
  const provider = getRoutingProvider();
  if (!provider) return NextResponse.json({ results: [], source: "no_key" });

  let body: { origins: LatLng[]; destination: LatLng };
  try {
    body = await req.json();
  } catch {
    return NextResponse.json({ error: "Invalid JSON body" }, { status: 400 });
  }
  const { origins, destination } = body ?? {};
  if (!Array.isArray(origins) || origins.length === 0 || !validLatLng(destination)) {
    return NextResponse.json({ error: "origins[] and destination are required" }, { status: 400 });
  }
  if (origins.length > 25) return NextResponse.json({ error: "Max 25 origins" }, { status: 400 });
  if (!origins.every(validLatLng)) return NextResponse.json({ error: "Invalid origin" }, { status: 400 });

  try {
    const results = await provider.matrix(origins, destination);
    return NextResponse.json({ results, source: provider.id, trafficAware: provider.trafficAware });
  } catch (err) {
    return NextResponse.json({ error: `Routing error: ${(err as Error).message}` }, { status: 502 });
  }
}
