import { NextResponse } from "next/server";
import { getSessionUser, toPublicUser } from "@/lib/server/auth";
import { isDbConfigured } from "@/lib/server/db";

// Session hydration for the client auth store (replaces supabase.auth.getSession).
export async function GET(req: Request) {
  if (!isDbConfigured()) return NextResponse.json({ configured: false, user: null });
  try {
    const u = await getSessionUser(req);
    return NextResponse.json(
      { configured: true, user: u ? toPublicUser(u) : null },
      { headers: { "cache-control": "no-store" } },
    );
  } catch {
    return NextResponse.json({ configured: true, user: null, error: "Account service unavailable." }, { status: 503 });
  }
}
