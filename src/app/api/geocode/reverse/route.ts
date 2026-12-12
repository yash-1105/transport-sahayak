import { NextResponse } from "next/server";
import { rateLimit } from "@/lib/server/rateLimit";
import { allowPaid, inServiceArea, readJson, validPoint } from "@/lib/server/google/guard";
import { googleReverseGeocode } from "@/lib/server/google/geocode";
import { GoogleUnavailable } from "@/lib/server/google/client";

// Reverse geocoding.
//
// GET  ?lat&lng → { label } from the stack's SELF-HOSTED Nominatim (regional
//      OSM extract, © OpenStreetMap contributors). This INDEPENDENT label is the
//      one that may be stored (incident records, Signals, volunteer registry),
//      put into SMS text, or given to the voice/chat AI. Never falls back to the
//      public nominatim.openstreetmap.org service.
// POST {lat,lng,display:"google"} → { label, displayLabel, displaySource }:
//      the same independent label PLUS, when the browser is on a Google map, a
//      Google Geocoding address for DISPLAY ONLY (Google Maps Content: shown
//      next to the Google map, never persisted or sent to an AI). If Google is
//      off/capped/failing, displayLabel is the independent label and
//      displaySource "nominatim" — never an invented address.

async function nominatimLabel(lat: number, lng: number): Promise<string | null> {
  const base = process.env.NOMINATIM_URL?.replace(/\/+$/, "");
  if (!base) return null;
  try {
    const res = await fetch(
      `${base}/reverse?format=jsonv2&lat=${lat}&lon=${lng}&zoom=17&addressdetails=1&accept-language=en-IN`,
      { cache: "no-store", signal: AbortSignal.timeout(5000) },
    );
    if (!res.ok) return null;
    const data = await res.json();
    const a = data.address ?? {};
    // Most specific useful parts first: a named place / road, then locality,
    // then city/district. De-duplicated (Nominatim often repeats suburb/city).
    const parts: string[] = [];
    for (const v of [
      a.amenity ?? a.building ?? a.shop ?? a.tourism,
      a.road ?? a.pedestrian,
      a.neighbourhood ?? a.quarter,
      a.suburb,
      a.city ?? a.town ?? a.village ?? a.county,
      a.state_district ?? a.state,
    ]) {
      if (typeof v === "string" && v.trim() && !parts.includes(v.trim())) parts.push(v.trim());
    }
    if (parts.length) return parts.slice(0, 4).join(", ");
    return typeof data.display_name === "string" ? data.display_name : null;
  } catch {
    return null;
  }
}

const coordLabel = (lat: number, lng: number) => `${lat.toFixed(5)}, ${lng.toFixed(5)}`;

export async function GET(req: Request) {
  const limited = rateLimit(req, "geocode", 120, 60_000);
  if (limited) return limited;
  const { searchParams } = new URL(req.url);
  const lat = Number(searchParams.get("lat"));
  const lng = Number(searchParams.get("lng"));
  if (!Number.isFinite(lat) || !Number.isFinite(lng) || Math.abs(lat) > 90 || Math.abs(lng) > 180) {
    return NextResponse.json({ error: "lat and lng required" }, { status: 400 });
  }
  if (!process.env.NOMINATIM_URL) return NextResponse.json({ error: "Geocoder not configured" }, { status: 503 });
  const label = await nominatimLabel(lat, lng);
  if (!label) return NextResponse.json({ error: "Geocoder unavailable" }, { status: 502 });
  return NextResponse.json({ label }, { headers: { "cache-control": "no-store" } });
}

export async function POST(req: Request) {
  const limited = rateLimit(req, "geocode", 120, 60_000);
  if (limited) return limited;
  const body = await readJson<{ lat?: unknown; lng?: unknown; display?: unknown }>(req, 1024);
  const pt = { lat: body?.lat, lng: body?.lng };
  if (!validPoint(pt)) return NextResponse.json({ error: "lat and lng required" }, { status: 400 });

  const independentRun = nominatimLabel(pt.lat, pt.lng);
  let displayLabel: string | null = null;
  let displaySource: "google" | "nominatim" | "coordinates" = "nominatim";
  let fallbackReason: string | undefined;
  if (body?.display === "google") {
    if (!inServiceArea(pt)) fallbackReason = "outside_service_area";
    else if (!(await allowPaid(req, "geocode", 30, 10 * 60_000))) fallbackReason = "rate_limited";
    else {
      try {
        displayLabel = await googleReverseGeocode(pt.lat, pt.lng);
        if (displayLabel) displaySource = "google";
        else fallbackReason = "zero_results";
      } catch (e) {
        fallbackReason = e instanceof GoogleUnavailable ? e.reason : "error";
      }
    }
  }
  const independent = await independentRun;
  const label = independent ?? coordLabel(pt.lat, pt.lng);
  if (!displayLabel) {
    displayLabel = label;
    displaySource = independent ? "nominatim" : "coordinates";
  }
  return NextResponse.json(
    { label, labelSource: independent ? "nominatim" : "coordinates", displayLabel, displaySource, fallbackReason },
    { headers: { "cache-control": "no-store" } },
  );
}
