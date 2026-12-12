import { NextResponse } from "next/server";
import { query, queryOne } from "@/lib/server/db";
import { rateLimit } from "@/lib/server/rateLimit";

export async function GET() {
  try {
    // Annotate each accident with its ambiguity-review status (read-path only).
    // This lets the PUBLIC density heatmap exclude 'ignored' duplicates and the
    // operator list dim them, WITHOUT any client reading incident_reviews.
    const rows = await query(
      `select a.*, r.review_status
         from reported_accidents a
         left join incident_reviews r on r.incident_id = a.id
        order by a.created_at desc
        limit 5000`,
    );
    return NextResponse.json(rows);
  } catch (e) {
    return NextResponse.json({ error: (e as Error).message }, { status: 500 });
  }
}

export async function POST(req: Request) {
  const limited = rateLimit(req, "accidents", 20, 10 * 60_000);
  if (limited) return limited;
  const body = await req.json().catch(() => ({}));
  const { id, lat, lng, location_label, description, severity, report_mode, flags, reported_date } = body;

  if (!id || lat == null || lng == null || !location_label || !report_mode) {
    return NextResponse.json({ error: "Missing required fields" }, { status: 400 });
  }
  if (!Number.isFinite(Number(lat)) || !Number.isFinite(Number(lng))) {
    return NextResponse.json({ error: "Invalid coordinates" }, { status: 400 });
  }
  const flagList = Array.isArray(flags) ? flags.filter((f) => typeof f === "string").slice(0, 30) : [];
  const date = typeof reported_date === "string" && /^\d{4}-\d{2}-\d{2}/.test(reported_date)
    ? reported_date.slice(0, 10) : null;

  try {
    const row = await queryOne(
      `insert into reported_accidents (id, lat, lng, location_label, description, severity, report_mode, flags, reported_date)
       values ($1, $2, $3, $4, $5, $6, $7, $8, coalesce($9::date, current_date)) returning *`,
      [String(id).slice(0, 100), Number(lat), Number(lng), String(location_label).slice(0, 500),
       description ? String(description).slice(0, 4000) : null, severity ? String(severity).slice(0, 40) : null,
       String(report_mode).slice(0, 40), flagList, date],
    );
    return NextResponse.json(row, { status: 201 });
  } catch (e) {
    const msg = (e as { code?: string }).code === "23505" ? "Duplicate report id" : (e as Error).message;
    return NextResponse.json({ error: msg }, { status: 500 });
  }
}
