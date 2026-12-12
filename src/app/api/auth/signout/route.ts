import { NextResponse } from "next/server";
import { clearSessionCookie, destroySession } from "@/lib/server/auth";

export async function POST(req: Request) {
  await destroySession(req).catch(() => {});
  const res = NextResponse.json({ ok: true });
  clearSessionCookie(res, req);
  return res;
}
