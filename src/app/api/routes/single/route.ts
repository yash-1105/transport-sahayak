// Single driving route (distance, duration, polyline).
//
// Request:  { origin, destination, provider?: "google" | "local" }
// Response: { route: { distanceMeters, durationSec, coords: [lat,lng][] } | null,
//             source: "google_routes" | "osrm" | "no_key", trafficAware,
//             independent?: { distanceMeters, durationSec } | null, fallbackReason? }
//
// Same provider rules as /api/routes/matrix: Google Routes computeRoutes
// (TRAFFIC_AWARE, departure now) only for a browser on a Google map; OSRM
// otherwise, on any Google refusal/error, and always for server-to-server
// callers. `independent` (OSRM, no traffic, no polyline) accompanies a Google
// route for the voice/chat briefing.

import { NextRequest, NextResponse } from "next/server";
import { rateLimit } from "@/lib/server/rateLimit";
import { isInternalRequest } from "@/lib/server/internal";
import { getRoutingProvider, validLatLng, type LatLng, type SingleRoute } from "@/lib/server/routing";
import { GoogleRoutesProvider } from "@/lib/server/google/routes";
import { GoogleUnavailable } from "@/lib/server/google/client";
import { allowPaid, inServiceArea, readJson } from "@/lib/server/google/guard";

export async function POST(req: NextRequest) {
  const limited = rateLimit(req, "routing", 60, 60_000);
  if (limited) return limited;

  const body = await readJson<{ origin?: LatLng; destination?: LatLng; provider?: string }>(req);
  if (!body || !validLatLng(body.origin) || !validLatLng(body.destination)) {
    return NextResponse.json({ error: "origin and destination are required" }, { status: 400 });
  }
  const { origin, destination } = body;

  const osrm = getRoutingProvider();
  const osrmRun: Promise<SingleRoute | null> = osrm ? osrm.route(origin, destination).catch(() => null) : Promise.resolve(null);

  let fallbackReason: string | undefined;
  if (body.provider === "google" && !isInternalRequest(req)) {
    if (!inServiceArea(origin) || !inServiceArea(destination)) fallbackReason = "outside_service_area";
    else if (!(await allowPaid(req, "route", 30, 10 * 60_000))) fallbackReason = "rate_limited";
    else {
      try {
        const route = await new GoogleRoutesProvider().route(origin, destination);
        if (route) {
          const ind = await osrmRun;
          return NextResponse.json({
            route,
            source: "google_routes",
            trafficAware: true,
            independent: ind ? { distanceMeters: ind.distanceMeters, durationSec: ind.durationSec } : null,
          });
        }
        fallbackReason = "no_route";
      } catch (e) {
        fallbackReason = e instanceof GoogleUnavailable ? e.reason : "error";
      }
    }
  }

  if (!osrm) return NextResponse.json({ route: null, source: "no_key", trafficAware: false, fallbackReason });
  const route = await osrmRun;
  return NextResponse.json({ route, source: osrm.id, trafficAware: false, fallbackReason });
}
