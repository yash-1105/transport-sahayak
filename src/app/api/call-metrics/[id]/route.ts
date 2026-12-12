import { NextResponse } from "next/server";
import { requireOperator } from "@/lib/server/auth";
import { queryOne } from "@/lib/server/db";

// One call's full metrics INCLUDING the transcript (operator-only drill-down,
// enforced server-side).
export async function GET(req: Request, { params }: { params: Promise<{ id: string }> }) {
  const u = await requireOperator(req);
  if (u instanceof NextResponse) return u;
  const { id } = await params;
  if (!/^[0-9a-f-]{36}$/i.test(id)) return NextResponse.json({ error: "Not found" }, { status: 404 });
  const data = await queryOne(`select * from voice_call_metrics where id = $1`, [id]);
  if (!data) return NextResponse.json({ error: "Not found" }, { status: 404 });
  return NextResponse.json(data);
}
