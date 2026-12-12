import { NextResponse } from "next/server";
import { query, queryOne } from "@/lib/server/db";
import { isInternalRequest } from "@/lib/server/internal";
import { rateLimit } from "@/lib/server/rateLimit";

// User-reported road defects. Public read (map layer); writes are open to
// guests too (reporting is deliberately NOT tied to an account) — protected by
// the same-origin check (src/proxy.ts) + a per-IP rate limit. The phone-call
// backend (Exotel complaint registration) writes with x-internal-token.
export async function GET() {
  try {
    const rows = await query(`select * from potholes order by created_at desc limit 5000`);
    return NextResponse.json(rows);
  } catch (e) {
    return NextResponse.json({ error: (e as Error).message }, { status: 500 });
  }
}

const SEVERITIES = new Set(["HIGH", "MEDIUM", "LOW"]);

export async function POST(req: Request) {
  if (!isInternalRequest(req)) {
    const limited = rateLimit(req, "potholes", 20, 10 * 60_000);
    if (limited) return limited;
  }
  const body = await req.json().catch(() => ({}));
  const { id, lat, lng, road, severity, description, reported_date } = body;

  if (!id || lat == null || lng == null || !road || !severity) {
    return NextResponse.json({ error: "Missing required fields" }, { status: 400 });
  }
  if (!Number.isFinite(Number(lat)) || !Number.isFinite(Number(lng)) || !SEVERITIES.has(String(severity))) {
    return NextResponse.json({ error: "Invalid fields" }, { status: 400 });
  }
  const date = typeof reported_date === "string" && /^\d{4}-\d{2}-\d{2}/.test(reported_date)
    ? reported_date.slice(0, 10) : null;

  try {
    const row = await queryOne(
      `insert into potholes (id, lat, lng, road, severity, description, reported_date)
       values ($1, $2, $3, $4, $5, $6, coalesce($7::date, current_date)) returning *`,
      [String(id).slice(0, 100), Number(lat), Number(lng), String(road).slice(0, 300), String(severity),
       description ? String(description).slice(0, 2000) : null, date],
    );
    return NextResponse.json(row, { status: 201 });
  } catch (e) {
    const msg = (e as { code?: string }).code === "23505" ? "Duplicate report id" : (e as Error).message;
    return NextResponse.json({ error: msg }, { status: 500 });
  }
}
