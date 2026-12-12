import { NextResponse } from "next/server";
import { rateLimit } from "@/lib/server/rateLimit";

// Landmark search on the SELF-HOSTED Nominatim (regional OSM extract,
// © OpenStreetMap contributors) — the fallback used when the Google map /
// Places search is unavailable. Free, local, never the public OSM service.
// GET ?q=… → { places: [{ id, name, address, lat, lng }] } (≤ 5).
const VIEWBOX = "91.45,26.35,92.05,25.95"; // Guwahati metro (preferred, not bounded)

export async function GET(req: Request) {
  const limited = rateLimit(req, "geocode", 60, 60_000);
  if (limited) return limited;
  const q = (new URL(req.url).searchParams.get("q") ?? "").replace(/\s+/g, " ").trim();
  if (q.length < 2 || q.length > 100) return NextResponse.json({ error: "q must be 2–100 characters" }, { status: 400 });
  const base = process.env.NOMINATIM_URL?.replace(/\/+$/, "");
  if (!base) return NextResponse.json({ source: "unavailable", places: [] });
  try {
    const url = `${base}/search?format=jsonv2&limit=5&countrycodes=in&accept-language=en-IN&viewbox=${VIEWBOX}&q=${encodeURIComponent(q)}`;
    const res = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(5000) });
    if (!res.ok) return NextResponse.json({ source: "unavailable", places: [] });
    const rows = (await res.json()) as { place_id?: number; name?: string; display_name?: string; lat?: string; lon?: string }[];
    const places = rows
      .map((r) => ({
        id: `osm-${r.place_id}`,
        name: r.name || (r.display_name ?? "").split(",")[0] || q,
        address: r.display_name ?? null,
        lat: Number(r.lat),
        lng: Number(r.lon),
      }))
      .filter((p) => Number.isFinite(p.lat) && Number.isFinite(p.lng));
    return NextResponse.json({ source: "nominatim", places }, { headers: { "cache-control": "no-store" } });
  } catch {
    return NextResponse.json({ source: "unavailable", places: [] });
  }
}
