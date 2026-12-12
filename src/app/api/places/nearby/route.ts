// On-demand Google Places (New) Nearby Search for one facility category around
// a point (map centre / incident / user location), triggered by an explicit
// user action — never on pan/zoom. Bounded radius and result count; Pro field
// mask only (no phone/hours/rating — those come from /api/places/details when
// the user selects ONE facility). Results are returned for display on the
// Google map only and are never stored or mirrored into the DPG registry.
//
// Request: { category, center: {lat,lng}, radiusM?, maxResults? }

import type { NextRequest } from "next/server";
import { rateLimit } from "@/lib/server/rateLimit";
import { allowPaid, inServiceArea, readJson, validPoint } from "@/lib/server/google/guard";
import { LIMITS } from "@/lib/server/google/config";
import { isPlaceCategory, nearbySearch, PLACE_CATEGORIES } from "@/lib/server/google/places";
import { badRequest, fromError, googleOk, googleUnavailable, tooMany } from "@/lib/server/google/respond";

export async function POST(req: NextRequest) {
  const limited = rateLimit(req, "places", 30, 60_000);
  if (limited) return limited;
  const body = await readJson<{ category?: unknown; center?: unknown; radiusM?: unknown; maxResults?: unknown }>(req, 2048);
  if (!body || !isPlaceCategory(body.category) || !validPoint(body.center)) {
    return badRequest("category and center {lat,lng} are required");
  }
  if (!inServiceArea(body.center)) return googleUnavailable("outside_service_area");
  const radius = typeof body.radiusM === "number" && Number.isFinite(body.radiusM) ? body.radiusM : LIMITS.nearbyDefaultRadiusM;
  const max = typeof body.maxResults === "number" && Number.isFinite(body.maxResults) ? body.maxResults : LIMITS.nearbyMaxResults;
  if (!(await allowPaid(req, "places", 20, 10 * 60_000))) return tooMany();
  try {
    const places = await nearbySearch(body.category, body.center, radius, max);
    return googleOk({
      category: body.category,
      label: PLACE_CATEGORIES[body.category].label,
      radiusM: Math.min(Math.max(500, Math.round(radius)), LIMITS.nearbyMaxRadiusM),
      places,
    });
  } catch (e) {
    return fromError(e);
  }
}
