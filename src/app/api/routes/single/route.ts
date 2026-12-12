// Single driving route (distance, duration, polyline) from the routing
// provider (self-hosted OSRM today — road-network estimate, NO live traffic).
// Used for the #1 hospital / nearest police / responder route overlays.
// Response shape is unchanged: { route: { distanceMeters, durationSec,
// coords: [lat,lng][] } | null, source, trafficAware }.

import { NextRequest, NextResponse } from "next/server";
import { rateLimit } from "@/lib/server/rateLimit";
import { getRoutingProvider, validLatLng, type LatLng } from "@/lib/server/routing";

export async function POST(req: NextRequest) {
  const limited = rateLimit(req, "routing", 60, 60_000);
  if (limited) return limited;
  const provider = getRoutingProvider();
  if (!provider) return NextResponse.json({ route: null, source: "no_key" });

  let body: { origin: LatLng; destination: LatLng };
  try {
    body = await req.json();
  } catch {
    return NextResponse.json({ error: "Invalid JSON body" }, { status: 400 });
  }
  if (!validLatLng(body?.origin) || !validLatLng(body?.destination)) {
    return NextResponse.json({ error: "origin and destination are required" }, { status: 400 });
  }
  try {
    const route = await provider.route(body.origin, body.destination);
    return NextResponse.json({ route, source: provider.id, trafficAware: provider.trafficAware });
  } catch (err) {
    return NextResponse.json({ error: `Routing error: ${(err as Error).message}` }, { status: 502 });
  }
}
