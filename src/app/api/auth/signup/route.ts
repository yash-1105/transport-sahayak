import { NextResponse } from "next/server";
import {
  createSession, hashPassword, normalizeEmail, setSessionCookie, toPublicUser, validatePassword,
} from "@/lib/server/auth";
import { withTransaction } from "@/lib/server/db";
import { rateLimit } from "@/lib/server/rateLimit";

// Citizen self-registration. ALWAYS creates role 'citizen' (operator/admin can
// only be provisioned by scripts/create-user.mjs). Like the prototype's
// Supabase setup (email confirmation disabled), the account is live
// immediately and a profiles shell row is seeded.
export async function POST(req: Request) {
  const limited = rateLimit(req, "signup", 5, 15 * 60_000);
  if (limited) return limited;

  const body = await req.json().catch(() => ({}));
  const email = normalizeEmail(body.email);
  if (!email) return NextResponse.json({ error: "That doesn't look like a valid email address." }, { status: 400 });
  const pwErr = validatePassword(body.password);
  if (pwErr) return NextResponse.json({ error: pwErr }, { status: 400 });
  const fullName =
    typeof body.fullName === "string" && body.fullName.trim() ? body.fullName.trim().slice(0, 120) : null;

  const passwordHash = await hashPassword(body.password);
  try {
    const user = await withTransaction(async (c) => {
      const r = await c.query(
        `insert into app_users (email, password_hash, full_name, role)
         values ($1, $2, $3, 'citizen')
         on conflict (email) do nothing
         returning id, email::text as email, full_name, role`,
        [email, passwordHash, fullName],
      );
      if (r.rowCount === 0) return null;
      await c.query(
        `insert into profiles (id, full_name, updated_at) values ($1, $2, now()) on conflict (id) do nothing`,
        [r.rows[0].id, fullName],
      );
      return r.rows[0];
    });
    if (!user) {
      return NextResponse.json({ error: "That email is already registered — try signing in instead." }, { status: 409 });
    }
    const token = await createSession(user.id, req);
    const res = NextResponse.json({ user: toPublicUser(user) }, { status: 201 });
    setSessionCookie(res, token, req);
    return res;
  } catch (e) {
    console.error("[auth] signup failed:", (e as Error).message);
    return NextResponse.json({ error: "Account service unavailable — please try again." }, { status: 503 });
  }
}
