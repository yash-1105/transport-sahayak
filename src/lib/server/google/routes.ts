// Google Routes API provider (traffic-aware drive times).
//
//  * computeRouteMatrix for N origins → 1 destination (responder matching);
//    computeRoutes for single routes + polylines.
//  * routingPreference TRAFFIC_AWARE — the latency-optimised traffic-aware mode
//    (Pro SKU). TRAFFIC_AWARE_OPTIMAL is deliberately NOT used: it is slower,
//    capped at 100 matrix elements and adds nothing meaningful for "which
//    nearby facility is closest by drive time right now".
//  * departureTime is OMITTED: Google then uses the request time ("departure
//    now"), which is exactly what the UI label promises.
//  * Explicit X-Goog-FieldMask on every call — only the fields we use.
//  * Results are used for the current request only; never persisted.

import { googleCall } from "./client";
import { LIMITS } from "./config";
import type { LatLng, MatrixResult, RoutingProvider, SingleRoute } from "@/lib/server/routing";

const MATRIX_URL = "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix";
const ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes";
const MATRIX_MASK = "originIndex,destinationIndex,duration,distanceMeters,status,condition";
const ROUTE_MASK = "routes.duration,routes.distanceMeters,routes.polyline.encodedPolyline";

const wp = (p: LatLng) => ({ waypoint: { location: { latLng: { latitude: p.lat, longitude: p.lng } } } });
const loc = (p: LatLng) => ({ location: { latLng: { latitude: p.lat, longitude: p.lng } } });

/** "123s" / "123.4s" → seconds (rounded). NaN when malformed. */
export function parseDuration(d: unknown): number {
  if (typeof d !== "string" || !/^\d+(\.\d+)?s$/.test(d)) return NaN;
  return Math.round(parseFloat(d));
}

/** Google encoded polyline → [lat, lng][] (precision 5). */
export function decodePolyline(encoded: string): [number, number][] {
  const out: [number, number][] = [];
  let i = 0;
  let lat = 0;
  let lng = 0;
  while (i < encoded.length) {
    for (const which of [0, 1]) {
      let shift = 0;
      let result = 0;
      let b: number;
      do {
        b = encoded.charCodeAt(i++) - 63;
        result |= (b & 0x1f) << shift;
        shift += 5;
      } while (b >= 0x20);
      const delta = result & 1 ? ~(result >> 1) : result >> 1;
      if (which === 0) lat += delta;
      else lng += delta;
    }
    out.push([lat / 1e5, lng / 1e5]);
  }
  return out.filter(([a, b]) => Number.isFinite(a) && Number.isFinite(b));
}

type MatrixElement = {
  originIndex?: number;
  destinationIndex?: number;
  duration?: string;
  distanceMeters?: number;
  condition?: string;
  status?: { code?: number };
};

export function parseMatrix(json: unknown): MatrixResult[] {
  const arr: MatrixElement[] = Array.isArray(json) ? json : [];
  const out: MatrixResult[] = [];
  for (const e of arr) {
    if (e.condition !== "ROUTE_EXISTS" || typeof e.originIndex !== "number") continue;
    if (e.status?.code) continue; // per-element error
    const sec = parseDuration(e.duration);
    if (!Number.isFinite(sec) || typeof e.distanceMeters !== "number") continue;
    out.push({ originIndex: e.originIndex, distanceMeters: Math.round(e.distanceMeters), durationSec: sec });
  }
  return out.sort((a, b) => a.originIndex - b.originIndex);
}

export class GoogleRoutesProvider implements RoutingProvider {
  id = "google_routes";
  trafficAware = true;

  async matrix(origins: LatLng[], destination: LatLng): Promise<MatrixResult[]> {
    const list = origins.slice(0, LIMITS.matrixMaxOrigins);
    const json = await googleCall<unknown>({
      api: "route_matrix",
      url: MATRIX_URL,
      fieldMask: MATRIX_MASK,
      elements: list.length, // × 1 destination
      body: {
        origins: list.map(wp),
        destinations: [wp(destination)],
        travelMode: "DRIVE",
        routingPreference: "TRAFFIC_AWARE",
      },
    });
    return parseMatrix(json);
  }

  async route(origin: LatLng, destination: LatLng): Promise<SingleRoute | null> {
    const json = await googleCall<{ routes?: { duration?: string; distanceMeters?: number; polyline?: { encodedPolyline?: string } }[] }>({
      api: "routes",
      url: ROUTES_URL,
      fieldMask: ROUTE_MASK,
      body: {
        origin: loc(origin),
        destination: loc(destination),
        travelMode: "DRIVE",
        routingPreference: "TRAFFIC_AWARE",
        computeAlternativeRoutes: false,
        polylineQuality: "OVERVIEW",
        languageCode: "en-IN",
        units: "METRIC",
      },
    });
    const r = json.routes?.[0];
    const sec = parseDuration(r?.duration);
    if (!r || !Number.isFinite(sec) || typeof r.distanceMeters !== "number" || !r.polyline?.encodedPolyline) return null;
    return { distanceMeters: Math.round(r.distanceMeters), durationSec: sec, coords: decodePolyline(r.polyline.encodedPolyline) };
  }
}
