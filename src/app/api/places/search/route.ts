// Landmark / place search (Google Places API (New) Text Search) for setting an
// incident location by name. Explicit user action only (submit, not per
// keystroke). ≤ 5 results, Pro field mask, location-biased to the service area.
//
// Request: { query, bias?: {lat,lng} }

import type { NextRequest } from "next/server";
import { rateLimit } from "@/lib/server/rateLimit";
import { allowPaid, inServiceArea, readJson, validPoint } from "@/lib/server/google/guard";
import { LIMITS } from "@/lib/server/google/config";
import { textSearch } from "@/lib/server/google/places";
import { badRequest, fromError, googleOk, tooMany } from "@/lib/server/google/respond";

const GUWAHATI = { lat: 26.1445, lng: 91.7362 };

export async function POST(req: NextRequest) {
  const limited = rateLimit(req, "places", 30, 60_000);
  if (limited) return limited;
  const body = await readJson<{ query?: unknown; bias?: unknown }>(req, 2048);
  const q = typeof body?.query === "string" ? body.query.replace(/\s+/g, " ").trim() : "";
  if (q.length < 2 || q.length > LIMITS.textQueryMaxLen) return badRequest(`query must be 2–${LIMITS.textQueryMaxLen} characters`);
  const bias = validPoint(body?.bias) && inServiceArea(body.bias) ? body.bias : GUWAHATI;
  if (!(await allowPaid(req, "places", 20, 10 * 60_000))) return tooMany();
  try {
    return googleOk({ places: await textSearch(q, bias) });
  } catch (e) {
    return fromError(e);
  }
}
