import { NextResponse } from "next/server";
import { isDbConfigured, query } from "@/lib/server/db";

// Container health check (deploy/docker-compose.yml). Reports only booleans.
export async function GET() {
  let db = false;
  if (isDbConfigured()) {
    try {
      await query("select 1");
      db = true;
    } catch {
      db = false;
    }
  }
  return NextResponse.json(
    { ok: db, db, commit: process.env.GIT_COMMIT ?? null },
    { status: db ? 200 : 503, headers: { "cache-control": "no-store" } },
  );
}
