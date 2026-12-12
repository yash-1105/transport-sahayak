import { NextResponse } from "next/server";
import {
  burnPasswordCheck, createSession, isOperatorRole, normalizeEmail, recordFailedLogin,
  recordSuccessfulLogin, setSessionCookie, toPublicUser, verifyPassword, type Role,
} from "@/lib/server/auth";
import { queryOne } from "@/lib/server/db";
import { rateLimit } from "@/lib/server/rateLimit";

// Email/password sign-in. `door` = "operator" | "admin" is used by the
// restricted sign-in entries: the role is checked BEFORE a session is created,
// so a citizen's credentials never produce a session through those doors.
export async function POST(req: Request) {
  const limited = rateLimit(req, "signin", 10, 5 * 60_000);
  if (limited) return limited;

  const body = await req.json().catch(() => ({}));
  const email = normalizeEmail(body.email);
  const password = typeof body.password === "string" ? body.password : "";
  const door = body.door === "operator" || body.door === "admin" ? (body.door as string) : null;
  const generic = NextResponse.json({ error: "Incorrect email or password." }, { status: 401 });
  if (!email || !password || password.length > 200) return generic;

  try {
    const user = await queryOne<{
      id: string; email: string; full_name: string | null; role: Role;
      password_hash: string; disabled: boolean; locked_until: Date | null;
    }>(
      `select id, email::text as email, full_name, role, password_hash, disabled, locked_until
         from app_users where email = $1`,
      [email],
    );
    if (!user) {
      await burnPasswordCheck(password);
      return generic;
    }
    if (user.locked_until && user.locked_until.getTime() > Date.now()) {
      return NextResponse.json(
        { error: "Too many failed attempts — this account is temporarily locked. Try again in 15 minutes." },
        { status: 429 },
      );
    }
    const ok = await verifyPassword(password, user.password_hash);
    if (!ok || user.disabled) {
      if (!ok) await recordFailedLogin(user.id);
      return generic;
    }
    if (door === "operator" && !isOperatorRole(user.role)) {
      return NextResponse.json({ error: "This account is not authorised for operator access." }, { status: 403 });
    }
    if (door === "admin" && user.role !== "admin") {
      return NextResponse.json({ error: "This account is not authorised for administrator access." }, { status: 403 });
    }
    await recordSuccessfulLogin(user.id);
    const token = await createSession(user.id, req);
    const res = NextResponse.json({ user: toPublicUser(user) });
    setSessionCookie(res, token, req);
    return res;
  } catch (e) {
    console.error("[auth] signin failed:", (e as Error).message);
    return NextResponse.json({ error: "Account service unavailable — please try again." }, { status: 503 });
  }
}
