// Place Details (New) for ONE facility the user selected: name, address, phone
// numbers, opening hours, operational status, rating, Google Maps link. These
// are Enterprise-tier fields, so they are fetched only here, on demand — never
// for every marker. Nothing is stored; a missing phone number is returned as
// null and shown as "not listed" (never guessed).
//
// Request: { placeId }

import type { NextRequest } from "next/server";
import { rateLimit } from "@/lib/server/rateLimit";
import { allowPaid, readJson } from "@/lib/server/google/guard";
import { placeDetails, validPlaceId } from "@/lib/server/google/places";
import { badRequest, fromError, googleOk, googleUnavailable, tooMany } from "@/lib/server/google/respond";

export async function POST(req: NextRequest) {
  const limited = rateLimit(req, "places", 30, 60_000);
  if (limited) return limited;
  const body = await readJson<{ placeId?: unknown }>(req, 1024);
  if (!body || !validPlaceId(body.placeId)) return badRequest("placeId is required");
  if (!(await allowPaid(req, "details", 15, 10 * 60_000))) return tooMany();
  try {
    const place = await placeDetails(body.placeId);
    return place ? googleOk({ place }) : googleUnavailable("not_found");
  } catch (e) {
    return fromError(e);
  }
}
