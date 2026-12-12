// Google Geocoding API — reverse geocoding for DISPLAY on the Google map.
//
// The returned address is Google Maps Content: it is shown to the user next to
// the Google map and is never persisted, published to Signals, put into an SMS
// text, or sent to an AI model. Persisted/AI paths use the independent
// (self-hosted Nominatim / OSM) label instead — see /api/geocode/reverse.

import { googleCall } from "./client";

const URL_BASE = "https://maps.googleapis.com/maps/api/geocode/json";
const ERRORS = new Set(["REQUEST_DENIED", "OVER_QUERY_LIMIT", "OVER_DAILY_LIMIT", "INVALID_REQUEST", "UNKNOWN_ERROR"]);

type GeoResult = { formatted_address?: string; types?: string[] };

/** Pick the most useful human-readable address: skip Plus Codes, drop the
 *  trailing ", India" and postcode noise, and prefer the most DETAILED label
 *  among the first few (most specific) results. In India many top results are
 *  "<plus code>, <locality>…" — stripping the code leaves just the locality
 *  (seen live: "Dispur, Guwahati, Assam"), while a later route/neighbourhood
 *  result names the road ("GS Rd, Ganeshguri, …"). Ties keep Google's order. */
export function pickAddress(results: GeoResult[]): string | null {
  let best: string | null = null;
  let bestParts = 0;
  for (const r of results.slice(0, 6)) {
    if (!r.formatted_address || r.types?.includes("plus_code")) continue;
    const label = r.formatted_address
      .replace(/^[23456789CFGHJMPQRVWX]{4,8}\+[23456789CFGHJMPQRVWX]{2,3},?\s*/i, "")
      .replace(/,\s*India$/i, "")
      .replace(/\s+\d{6}(?=,|$)/, "")
      .trim();
    if (!label) continue;
    const parts = label.split(",").filter((x) => x.trim()).length;
    if (parts > bestParts) {
      best = label;
      bestParts = parts;
    }
  }
  return best;
}

export async function googleReverseGeocode(lat: number, lng: number): Promise<string | null> {
  const json = await googleCall<{ status?: string; results?: GeoResult[] }>({
    api: "geocoding",
    url: `${URL_BASE}?latlng=${lat.toFixed(6)},${lng.toFixed(6)}&language=en&region=in`,
    method: "GET",
    keyInQuery: true,
    bodyError: (j) => {
      const s = (j as { status?: string } | null)?.status ?? "";
      return ERRORS.has(s) ? s : null;
    },
  });
  if (json.status !== "OK") return null; // ZERO_RESULTS
  return pickAddress(json.results ?? []);
}
