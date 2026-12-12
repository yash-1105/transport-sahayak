// Drive-time matrix (N origins → 1 destination).
//
// Request:  { origins: {lat,lng}[], destination: {lat,lng}, provider?: "google" | "local" }
// Response: { results: [{ originIndex, distanceMeters, durationSec }],
//             source: "google_routes" | "osrm" | "no_key", trafficAware,
//             independent?: MatrixResult[] | null, fallbackReason? }
//
//  * provider "google" (sent only by a browser that is showing a Google map):
//    Google Routes computeRouteMatrix, TRAFFIC_AWARE, ≤ GOOGLE_MATRIX_MAX_ORIGINS
//    elements — falls back to OSRM on any refusal (switch off, cap reached,
//    breaker open, per-user limit) or error.
//  * Otherwise — and ALWAYS for server-to-server callers (the Python backend's
//    phone/chat tools, whose ETAs are spoken or given to an AI model) — the
//    self-hosted OSRM road-network estimate (no live traffic).
//  * `independent` is the OSRM result computed alongside a Google matrix: the
//    estimate the voice/chat closing briefing may use (Google drive times must
//    not be converted to speech or fed to an LLM).

import { NextRequest, NextResponse } from "next/server";
import { rateLimit } from "@/lib/server/rateLimit";
import { isInternalRequest } from "@/lib/server/internal";
import { getRoutingProvider, validLatLng, type LatLng, type MatrixResult } from "@/lib/server/routing";
import { GoogleRoutesProvider } from "@/lib/server/google/routes";
import { GoogleUnavailable } from "@/lib/server/google/client";
import { LIMITS } from "@/lib/server/google/config";
import { allowPaid, inServiceArea, readJson } from "@/lib/server/google/guard";

export type { MatrixResult } from "@/lib/server/routing";

export async function POST(req: NextRequest) {
  const limited = rateLimit(req, "routing", 60, 60_000);
  if (limited) return limited;

  const body = await readJson<{ origins?: LatLng[]; destination?: LatLng; provider?: string }>(req);
  if (!body) return NextResponse.json({ error: "Invalid JSON body" }, { status: 400 });
  const { origins, destination } = body;
  if (!Array.isArray(origins) || origins.length === 0 || !validLatLng(destination)) {
    return NextResponse.json({ error: "origins[] and destination are required" }, { status: 400 });
  }
  if (origins.length > 25) return NextResponse.json({ error: "Max 25 origins" }, { status: 400 });
  if (!origins.every(validLatLng)) return NextResponse.json({ error: "Invalid origin" }, { status: 400 });

  const osrm = getRoutingProvider();
  const osrmRun: Promise<MatrixResult[] | null> = osrm
    ? osrm.matrix(origins, destination).catch(() => null)
    : Promise.resolve(null);

  let fallbackReason: string | undefined;
  const wantGoogle = body.provider === "google" && !isInternalRequest(req);
  if (wantGoogle) {
    if (origins.length > LIMITS.matrixMaxOrigins) fallbackReason = "too_many_origins";
    else if (!inServiceArea(destination)) fallbackReason = "outside_service_area";
    else if (!(await allowPaid(req, "matrix", 10, 10 * 60_000))) fallbackReason = "rate_limited";
    else {
      try {
        const results = await new GoogleRoutesProvider().matrix(origins, destination);
        if (results.length > 0) {
          return NextResponse.json({ results, source: "google_routes", trafficAware: true, independent: await osrmRun });
        }
        fallbackReason = "no_routes";
      } catch (e) {
        fallbackReason = e instanceof GoogleUnavailable ? e.reason : "error";
      }
    }
  }

  if (!osrm) return NextResponse.json({ results: [], source: "no_key", trafficAware: false, fallbackReason });
  const results = await osrmRun;
  if (!results) return NextResponse.json({ error: "Routing error" }, { status: 502 });
  return NextResponse.json({ results, source: osrm.id, trafficAware: false, fallbackReason });
}
