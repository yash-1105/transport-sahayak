// Google Maps Platform configuration (server side).
//
// Scope (2026-12 restoration): Google is used ONLY for mapping, routing,
// Places and geocoding — never for AI. The private GOOGLE_MAPS_SERVER_KEY is
// read here, in server code only; it is never placed in a NEXT_PUBLIC_
// variable, a response body, a log line or an error message.
//
// Every paid API is individually switchable and capped. When a switch is off,
// a cap is reached, or the circuit breaker is open, callers fall back to the
// self-hosted stack (MapLibre / OSRM / Nominatim) with truthful labels.

export type GoogleApi =
  | "maps_js" //          Dynamic Maps load (counted via /api/maps/session)
  | "routes" //           Routes API computeRoutes (TRAFFIC_AWARE → Pro SKU)
  | "route_matrix" //     Routes API computeRouteMatrix — capped on ELEMENTS
  | "places_nearby" //    Places API (New) Nearby Search (Pro field mask)
  | "places_text" //      Places API (New) Text Search (Pro field mask)
  | "places_text_ids" //  Places API (New) Text Search, IDs-only mask (Essentials, $0)
  | "places_details" //   Place Details (New) incl. phone/hours/rating (Enterprise)
  | "geocoding"; //       Geocoding API reverse geocode (Essentials)

export const GOOGLE_APIS: GoogleApi[] = [
  "maps_js",
  "routes",
  "route_matrix",
  "places_nearby",
  "places_text",
  "places_text_ids",
  "places_details",
  "geocoding",
];

// Conservative defaults: every monthly default stays BELOW the corresponding
// Google free monthly usage cap (Essentials 10k, Pro 5k, Enterprise 1k events —
// developers.google.com/maps/billing-and-pricing/pricing, read 2026-12), so a
// default deployment should not incur charges. route_matrix caps count ELEMENTS.
const DEFAULT_CAPS: Record<GoogleApi, { day: number; month: number }> = {
  maps_js: { day: 300, month: 9000 },
  routes: { day: 150, month: 4500 },
  route_matrix: { day: 150, month: 4500 },
  places_nearby: { day: 100, month: 3000 },
  places_text: { day: 100, month: 3000 },
  places_text_ids: { day: 300, month: 9000 },
  places_details: { day: 30, month: 900 },
  geocoding: { day: 300, month: 9000 },
};

function envFlag(name: string, dflt: boolean): boolean {
  const v = process.env[name]?.trim().toLowerCase();
  if (!v) return dflt;
  return !["0", "false", "off", "no", "disabled"].includes(v);
}

function envInt(name: string, dflt: number): number {
  const n = Number(process.env[name]);
  return Number.isFinite(n) && n >= 0 ? Math.floor(n) : dflt;
}

export function serverKey(): string | null {
  const k = process.env.GOOGLE_MAPS_SERVER_KEY?.trim();
  return k ? k : null;
}

/** Build-time browser key presence (inlined by Next.js; the value is public by design). */
export function browserKeyConfigured(): boolean {
  return !!process.env.NEXT_PUBLIC_GOOGLE_MAPS_BROWSER_KEY?.trim();
}

/** Master + per-API switches. */
export function apiEnabled(api: GoogleApi): boolean {
  if (!envFlag("GOOGLE_MAPS_ENABLED", true)) return false;
  switch (api) {
    case "maps_js":
      return browserKeyConfigured() && envFlag("GOOGLE_MAPS_JS_ENABLED", true);
    case "routes":
    case "route_matrix":
      return !!serverKey() && envFlag("GOOGLE_ROUTES_ENABLED", true);
    case "places_nearby":
    case "places_text":
    case "places_text_ids":
      return !!serverKey() && envFlag("GOOGLE_PLACES_ENABLED", true);
    case "places_details":
      return !!serverKey() && envFlag("GOOGLE_PLACES_ENABLED", true) && envFlag("GOOGLE_PLACE_DETAILS_ENABLED", true);
    case "geocoding":
      return !!serverKey() && envFlag("GOOGLE_GEOCODING_ENABLED", true);
  }
}

export function caps(api: GoogleApi): { day: number; month: number } {
  const d = DEFAULT_CAPS[api];
  const up = api.toUpperCase();
  return {
    day: envInt(`GOOGLE_CAP_${up}_DAY`, d.day),
    month: envInt(`GOOGLE_CAP_${up}_MONTH`, d.month),
  };
}

/** Hard request limits (validated before any Google call). */
export const LIMITS = {
  matrixMaxOrigins: Math.min(envInt("GOOGLE_MATRIX_MAX_ORIGINS", 10), 25),
  nearbyMaxRadiusM: Math.min(envInt("GOOGLE_PLACES_MAX_RADIUS_M", 10_000), 50_000),
  nearbyDefaultRadiusM: 5_000,
  nearbyMaxResults: Math.min(envInt("GOOGLE_PLACES_MAX_RESULTS", 10), 20),
  textMaxResults: 5,
  textQueryMaxLen: 100,
  timeoutMs: envInt("GOOGLE_TIMEOUT_MS", 8_000),
};
