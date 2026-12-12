import { NextResponse } from "next/server";
import { rateLimit } from "@/lib/server/rateLimit";

// Server-side reverse geocoding against the stack's self-hosted Nominatim
// (NOMINATIM_URL, regional OSM extract). Data © OpenStreetMap contributors.
// Never falls back to the public nominatim.openstreetmap.org service.
export async function GET(req: Request) {
  const limited = rateLimit(req, "geocode", 120, 60_000);
  if (limited) return limited;
  const { searchParams } = new URL(req.url);
  const lat = Number(searchParams.get("lat"));
  const lng = Number(searchParams.get("lng"));
  if (!Number.isFinite(lat) || !Number.isFinite(lng) || Math.abs(lat) > 90 || Math.abs(lng) > 180) {
    return NextResponse.json({ error: "lat and lng required" }, { status: 400 });
  }
  const base = process.env.NOMINATIM_URL?.replace(/\/+$/, "");
  if (!base) return NextResponse.json({ error: "Geocoder not configured" }, { status: 503 });

  try {
    const res = await fetch(
      `${base}/reverse?format=jsonv2&lat=${lat}&lon=${lng}&zoom=16&addressdetails=1&accept-language=en-IN`,
      { cache: "no-store", signal: AbortSignal.timeout(5000) },
    );
    if (!res.ok) return NextResponse.json({ error: "Geocoder error" }, { status: 502 });
    const data = await res.json();
    const a = data.address ?? {};
    const parts = [
      a.road ?? a.neighbourhood ?? a.suburb,
      a.city ?? a.town ?? a.village ?? a.county,
      a.state_district ?? a.state,
    ].filter(Boolean);
    const label = parts.length ? parts.join(", ") : (data.display_name ?? `${lat.toFixed(5)}, ${lng.toFixed(5)}`);
    return NextResponse.json({ label }, { headers: { "cache-control": "no-store" } });
  } catch {
    return NextResponse.json({ error: "Geocoder unavailable" }, { status: 502 });
  }
}
