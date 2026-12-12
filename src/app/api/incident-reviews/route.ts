import { NextResponse } from "next/server";
import { requireOperator } from "@/lib/server/auth";
import { query, queryOne } from "@/lib/server/db";

// Incident ambiguity reviews — OPERATOR-ONLY (enforced here, server-side; the
// Supabase version relied on UI gating with permissive RLS).
// review_status: 'open' | 'ignored' | 'kept'.
const STATUSES = new Set(["open", "ignored", "kept"]);

export async function GET(req: Request) {
  const u = await requireOperator(req);
  if (u instanceof NextResponse) return u;
  const rows = await query(`select * from incident_reviews`);
  return NextResponse.json(rows);
}

export async function POST(req: Request) {
  const u = await requireOperator(req);
  if (u instanceof NextResponse) return u;
  const body = await req.json().catch(() => null);
  if (!body) return NextResponse.json({ error: "Invalid JSON" }, { status: 400 });
  const incident_id = body.incident_id as string | undefined;
  const review_status = body.review_status as string | undefined;
  if (!incident_id || !review_status) {
    return NextResponse.json({ error: "incident_id and review_status are required" }, { status: 400 });
  }
  if (!STATUSES.has(review_status)) {
    return NextResponse.json({ error: "invalid review_status" }, { status: 400 });
  }
  const row = await queryOne(
    `insert into incident_reviews (incident_id, review_status, duplicate_of, reviewed_at)
     values ($1, $2, $3, now())
     on conflict (incident_id) do update
       set review_status = excluded.review_status, duplicate_of = excluded.duplicate_of, reviewed_at = excluded.reviewed_at
     returning *`,
    [String(incident_id).slice(0, 100), review_status, body.duplicate_of ? String(body.duplicate_of).slice(0, 100) : null],
  );
  return NextResponse.json(row, { status: 200 });
}
