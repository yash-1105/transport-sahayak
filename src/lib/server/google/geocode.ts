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
 *  trailing ", India" and postcode noise. */
export function pickAddress(results: GeoResult[]): string | null {
  for (const r of results) {
    if (!r.formatted_address || r.types?.includes("plus_code")) continue;
    const label = r.formatted_address
      .replace(/^[23456789CFGHJMPQRVWX]{4,8}\+[23456789CFGHJMPQRVWX]{2,3},?\s*/i, "")
      .replace(/,\s*India$/i, "")
      .replace(/\s+\d{6}(?=,|$)/, "")
      .trim();
    if (label) return label;
  }
  return null;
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
