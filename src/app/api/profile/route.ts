import { NextResponse } from "next/server";
import { requireUser } from "@/lib/server/auth";
import { query, queryOne } from "@/lib/server/db";
import { buildUpsert, coerceColumns, type ColKind } from "@/lib/server/rows";

// The signed-in citizen's OWN safety profile (replaces the RLS-scoped
// browser-direct Supabase reads/writes: "own profile read/insert/update").
// Medical + emergency-contact PII — never exposed to anyone but the owner.
const COLS: Record<string, ColKind> = {
  full_name: "text", phone: "text", blood_group: "text", date_of_birth: "date", home_city: "text",
  allergies: "text", medical_conditions: "text", medications: "text",
  emergency_contact_1_name: "text", emergency_contact_1_phone: "text", emergency_contact_1_relation: "text",
  emergency_contact_2_name: "text", emergency_contact_2_phone: "text", emergency_contact_2_relation: "text",
  vehicle_registration: "text", consent_share_medical: "bool",
};

export async function GET(req: Request) {
  const u = await requireUser(req);
  if (u instanceof NextResponse) return u;
  const row = await queryOne(`select * from profiles where id = $1`, [u.id]);
  return NextResponse.json({ profile: row }, { headers: { "cache-control": "no-store" } });
}

export async function PUT(req: Request) {
  const u = await requireUser(req);
  if (u instanceof NextResponse) return u;
  const body = await req.json().catch(() => null);
  if (!body || typeof body !== "object") return NextResponse.json({ error: "Invalid JSON" }, { status: 400 });
  const cols = coerceColumns(body, COLS);
  const { text, params } = buildUpsert("profiles", "id", u.id, cols, "updated_at = now()");
  try {
    const rows = await query(text, params);
    return NextResponse.json({ profile: rows[0] ?? null });
  } catch (e) {
    console.error("[profile] save failed:", (e as Error).message);
    return NextResponse.json({ error: "Could not save your profile — please try again." }, { status: 500 });
  }
}
