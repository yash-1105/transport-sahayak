// Map-load ticket. The browser asks here BEFORE creating a Google map, so each
// Dynamic Maps load is counted against the deployment's day/month caps and the
// GOOGLE_MAPS_JS_ENABLED switch can turn Google Maps off at runtime. Refused →
// the client renders the self-hosted MapLibre map instead (and then uses only
// self-hosted routing/geocoding — no Google content on a non-Google map).
//
// Also reports which server-side Google features are currently usable so the
// UI can hide (not break) Places / traffic-aware routing when they are off.

import type { NextRequest } from "next/server";
import { NextResponse } from "next/server";
import { takeToken, clientIp } from "@/lib/server/rateLimit";
import { reserve, available } from "@/lib/server/google/usage";

const NO_STORE = { "cache-control": "no-store" };

export async function POST(req: NextRequest) {
  const features = {
    routes: available("routes") && available("route_matrix"),
    places: available("places_nearby") && available("places_text"),
    details: available("places_details"),
    geocoding: available("geocoding"),
  };
  // Per-IP: a page load creates 1 map; the volunteer picker / operator compare
  // view create more. 30 per 10 min is generous for humans, bounds scripts.
  if (!takeToken(`maps-session:${clientIp(req)}`, 30, 10 * 60_000)) {
    return NextResponse.json({ provider: "local", reason: "rate_limited", features }, { headers: NO_STORE });
  }
  const r = await reserve("maps_js");
  if (!r.ok) return NextResponse.json({ provider: "local", reason: r.reason, features }, { headers: NO_STORE });
  return NextResponse.json({ provider: "google", features }, { headers: NO_STORE });
}
