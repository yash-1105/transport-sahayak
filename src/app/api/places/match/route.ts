// "Contact details from Google" for a facility that comes from the independent
// registry (curated / OpenStreetMap). Two steps, both on explicit user action:
//   1. Text Search with the IDs-only field mask (Essentials SKU, no charge),
//      biased to a 500 m circle around the registry coordinates;
//   2. Place Details for that ID (Enterprise: phone / hours / rating).
// The match is accepted only if Google's place lies within 500 m of the
// registry point — otherwise "no matching listing" (never a guessed number).
// Nothing is written back to the registry: the result is display-only.
//
// Request: { name, lat, lng }

import type { NextRequest } from "next/server";
import { rateLimit } from "@/lib/server/rateLimit";
import { allowPaid, inServiceArea, readJson, validPoint } from "@/lib/server/google/guard";
import { findPlaceId, placeDetails } from "@/lib/server/google/places";
import { badRequest, fromError, googleOk, googleUnavailable, tooMany } from "@/lib/server/google/respond";

const MAX_MATCH_M = 500;
function metres(a: { lat: number; lng: number }, b: { lat: number; lng: number }) {
  const R = 6_371_000;
  const dLat = ((b.lat - a.lat) * Math.PI) / 180;
  const dLng = ((b.lng - a.lng) * Math.PI) / 180;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos((a.lat * Math.PI) / 180) * Math.cos((b.lat * Math.PI) / 180) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
}

export async function POST(req: NextRequest) {
  const limited = rateLimit(req, "places", 30, 60_000);
  if (limited) return limited;
  const body = await readJson<{ name?: unknown; lat?: unknown; lng?: unknown }>(req, 2048);
  const name = typeof body?.name === "string" ? body.name.replace(/\s+/g, " ").trim() : "";
  const pt = { lat: body?.lat, lng: body?.lng };
  if (name.length < 2 || name.length > 120 || !validPoint(pt)) return badRequest("name, lat and lng are required");
  if (!inServiceArea(pt)) return googleUnavailable("outside_service_area");
  if (!(await allowPaid(req, "details", 15, 10 * 60_000))) return tooMany();
  try {
    const id = await findPlaceId(name, pt);
    if (!id) return googleUnavailable("no_match");
    const place = await placeDetails(id);
    if (!place) return googleUnavailable("no_match");
    const distanceM = Math.round(metres(pt, place));
    if (distanceM > MAX_MATCH_M) return googleUnavailable("no_match");
    return googleOk({ place, distanceM });
  } catch (e) {
    return fromError(e);
  }
}
