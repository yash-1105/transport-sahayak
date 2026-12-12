import { NextResponse } from "next/server";
import { requireUser } from "@/lib/server/auth";
import { query, queryOne } from "@/lib/server/db";
import { buildUpsert, coerceColumns, type ColKind } from "@/lib/server/rows";

// The signed-in user's OWN Suraksha Mitra (volunteer) registration — a
// registration RECORD only (never "activated"/"dispatched"). Replaces the
// RLS-scoped browser-direct Supabase upsert ("own mitra read/insert/update").
const COLS: Record<string, ColKind> = {
  full_name: "text", phone: "text", email: "text", occupation: "text",
  first_aid_trained: "bool", first_aid_level: "text",
  base_lat: "float", base_lng: "float", location_label: "text", coverage_radius_km: "int",
  availability: "text", vehicle_available: "bool", blood_group: "text", languages: "text",
  good_samaritan_consent: "bool",
};
const ALLOWED_RADII = new Set([5, 8, 10]);

export async function GET(req: Request) {
  const u = await requireUser(req);
  if (u instanceof NextResponse) return u;
  const row = await queryOne(`select * from suraksha_mitra where user_id = $1`, [u.id]);
  return NextResponse.json({ registration: row }, { headers: { "cache-control": "no-store" } });
}

export async function PUT(req: Request) {
  const u = await requireUser(req);
  if (u instanceof NextResponse) return u;
  const body = await req.json().catch(() => null);
  if (!body || typeof body !== "object") return NextResponse.json({ error: "Invalid JSON" }, { status: 400 });
  const cols = coerceColumns(body, COLS);

  // Same requirements the form enforces (full name, phone, location).
  if (!cols.full_name || !cols.phone) {
    return NextResponse.json({ error: "Full name and phone are required." }, { status: 400 });
  }
  const lat = cols.base_lat, lng = cols.base_lng;
  if (typeof lat !== "number" || typeof lng !== "number" || Math.abs(lat) > 90 || Math.abs(lng) > 180) {
    return NextResponse.json({ error: "Please set your location." }, { status: 400 });
  }
  if (cols.coverage_radius_km != null && !ALLOWED_RADII.has(cols.coverage_radius_km as number)) {
    cols.coverage_radius_km = 8;
  }
  cols.status = "registered";

  const { text, params } = buildUpsert("suraksha_mitra", "user_id", u.id, cols);
  try {
    const rows = await query(text, params);
    return NextResponse.json({ registration: rows[0] ?? null });
  } catch (e) {
    console.error("[suraksha-mitra] save failed:", (e as Error).message);
    return NextResponse.json({ error: "Could not save your registration — please try again." }, { status: 500 });
  }
}
