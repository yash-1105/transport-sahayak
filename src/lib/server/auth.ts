import { createHash, randomBytes, scrypt as scryptCb, timingSafeEqual, type ScryptOptions } from "node:crypto";
import { NextResponse } from "next/server";
import { query, queryOne } from "@/lib/server/db";

// Backend-managed authentication (replaces Supabase Auth, 2026-12).
//
//  * Passwords: scrypt (N=2^15, r=8, p=1, 64-byte key, 16-byte random salt),
//    stored as  scrypt$N$r$p$<salt b64>$<hash b64>  — verified in constant time.
//  * Sessions: 32 random bytes in an HttpOnly, SameSite=Lax cookie (Secure
//    whenever the request arrived over HTTPS, or COOKIE_SECURE=true). Only the
//    SHA-256 of the token is stored server-side (app_sessions), with an
//    absolute expiry (SESSION_TTL_DAYS, default 7) and sliding refresh.
//  * Roles: 'citizen' | 'operator' | 'admin'. Signup can only ever create a
//    citizen; operator/admin are granted solely by scripts/create-user.mjs run
//    by a server administrator. admin ⊇ operator.
//  * CSRF: every state-changing /api request must be same-origin (src/proxy.ts),
//    on top of SameSite=Lax.

export type Role = "citizen" | "operator" | "admin";

export interface SessionUser {
  id: string;
  email: string;
  full_name: string | null;
  role: Role;
}

// What the browser receives — the same fields the Supabase User object exposed
// to the UI (id, email, user_metadata.full_name), plus the server-derived role.
export interface PublicUser {
  id: string;
  email: string;
  role: Role;
  user_metadata: { full_name?: string };
}

export const SESSION_COOKIE = "ts_session";
const SESSION_TTL_MS = Number(process.env.SESSION_TTL_DAYS ?? 7) * 24 * 3600 * 1000;
const SCRYPT = { N: 1 << 15, r: 8, p: 1, keylen: 64 };
const MAX_FAILED = 8;
const LOCK_MS = 15 * 60 * 1000;

function scrypt(password: string, salt: Buffer, keylen: number, opts: ScryptOptions): Promise<Buffer> {
  return new Promise((resolve, reject) =>
    scryptCb(password, salt, keylen, opts, (err, key) => (err ? reject(err) : resolve(key))),
  );
}

export async function hashPassword(password: string): Promise<string> {
  const salt = randomBytes(16);
  const key = await scrypt(password.normalize("NFKC"), salt, SCRYPT.keylen, {
    N: SCRYPT.N, r: SCRYPT.r, p: SCRYPT.p, maxmem: 128 * 1024 * 1024,
  });
  return `scrypt$${SCRYPT.N}$${SCRYPT.r}$${SCRYPT.p}$${salt.toString("base64")}$${key.toString("base64")}`;
}

export async function verifyPassword(password: string, stored: string): Promise<boolean> {
  const parts = stored.split("$");
  if (parts.length !== 6 || parts[0] !== "scrypt") return false;
  const [, n, r, p, saltB64, hashB64] = parts;
  const expected = Buffer.from(hashB64, "base64");
  const key = await scrypt(password.normalize("NFKC"), Buffer.from(saltB64, "base64"), expected.length, {
    N: Number(n), r: Number(r), p: Number(p), maxmem: 128 * 1024 * 1024,
  });
  return key.length === expected.length && timingSafeEqual(key, expected);
}

// A fixed dummy hash so a login for an unknown email costs the same scrypt work
// as a real one (no user-enumeration timing side channel).
let dummyHash: Promise<string> | null = null;
export function burnPasswordCheck(password: string): Promise<boolean> {
  dummyHash ??= hashPassword(randomBytes(16).toString("hex"));
  return dummyHash.then((h) => verifyPassword(password, h));
}

export function validatePassword(pw: unknown): string | null {
  if (typeof pw !== "string" || pw.length < 8) return "Password is too weak — use at least 8 characters.";
  if (pw.length > 200) return "Password is too long.";
  return null;
}

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
export function normalizeEmail(email: unknown): string | null {
  if (typeof email !== "string") return null;
  const e = email.trim().toLowerCase();
  return e.length <= 254 && EMAIL_RE.test(e) ? e : null;
}

const sha256 = (s: string) => createHash("sha256").update(s).digest("hex");

function readCookie(req: Request, name: string): string | null {
  const raw = req.headers.get("cookie");
  if (!raw) return null;
  for (const part of raw.split(";")) {
    const i = part.indexOf("=");
    if (i > 0 && part.slice(0, i).trim() === name) return decodeURIComponent(part.slice(i + 1).trim());
  }
  return null;
}

function isSecureRequest(req: Request): boolean {
  if (process.env.COOKIE_SECURE === "true") return true;
  if (process.env.COOKIE_SECURE === "false") return false;
  const proto = req.headers.get("x-forwarded-proto");
  return proto ? proto.split(",")[0].trim() === "https" : new URL(req.url).protocol === "https:";
}

export function toPublicUser(u: SessionUser): PublicUser {
  return {
    id: u.id,
    email: u.email,
    role: u.role,
    user_metadata: u.full_name ? { full_name: u.full_name } : {},
  };
}

export async function createSession(userId: string, req: Request): Promise<string> {
  const token = randomBytes(32).toString("base64url");
  await query(
    `insert into app_sessions (token_hash, user_id, expires_at, user_agent, ip)
     values ($1, $2, now() + ($3 || ' milliseconds')::interval, $4, $5)`,
    [
      sha256(token),
      userId,
      String(SESSION_TTL_MS),
      (req.headers.get("user-agent") ?? "").slice(0, 300),
      req.headers.get("x-real-ip") ?? null,
    ],
  );
  // Opportunistic cleanup of long-expired sessions (cheap, indexed).
  await query(`delete from app_sessions where expires_at < now() - interval '1 day'`).catch(() => {});
  return token;
}

export function setSessionCookie(res: NextResponse, token: string, req: Request): void {
  res.cookies.set(SESSION_COOKIE, token, {
    httpOnly: true,
    secure: isSecureRequest(req),
    sameSite: "lax",
    path: "/",
    maxAge: Math.floor(SESSION_TTL_MS / 1000),
  });
}

export function clearSessionCookie(res: NextResponse, req: Request): void {
  res.cookies.set(SESSION_COOKIE, "", {
    httpOnly: true, secure: isSecureRequest(req), sameSite: "lax", path: "/", maxAge: 0,
  });
}

export async function destroySession(req: Request): Promise<void> {
  const token = readCookie(req, SESSION_COOKIE);
  if (token) await query(`delete from app_sessions where token_hash = $1`, [sha256(token)]);
}

/** The signed-in user for this request, or null. Slides the expiry forward. */
export async function getSessionUser(req: Request): Promise<SessionUser | null> {
  const token = readCookie(req, SESSION_COOKIE);
  if (!token || token.length > 100) return null;
  const row = await queryOne<SessionUser & { expires_at: Date }>(
    `select u.id, u.email::text as email, u.full_name, u.role, s.expires_at
       from app_sessions s join app_users u on u.id = s.user_id
      where s.token_hash = $1 and s.expires_at > now() and not u.disabled`,
    [sha256(token)],
  );
  if (!row) return null;
  // Sliding refresh: once less than half the TTL remains, extend it.
  if (row.expires_at.getTime() - Date.now() < SESSION_TTL_MS / 2) {
    await query(
      `update app_sessions set expires_at = now() + ($2 || ' milliseconds')::interval, last_seen_at = now()
        where token_hash = $1`,
      [sha256(token), String(SESSION_TTL_MS)],
    ).catch(() => {});
  }
  return { id: row.id, email: row.email, full_name: row.full_name, role: row.role };
}

export const isOperatorRole = (r: Role | null | undefined) => r === "operator" || r === "admin";

export function unauthorized(): NextResponse {
  return NextResponse.json({ error: "Sign in required." }, { status: 401 });
}
export function forbidden(): NextResponse {
  return NextResponse.json({ error: "Operator access required." }, { status: 403 });
}

/** Route guard: returns the user, or a 401/403 response to return as-is. */
export async function requireUser(req: Request): Promise<SessionUser | NextResponse> {
  const u = await getSessionUser(req);
  return u ?? unauthorized();
}
export async function requireOperator(req: Request): Promise<SessionUser | NextResponse> {
  const u = await getSessionUser(req);
  if (!u) return unauthorized();
  return isOperatorRole(u.role) ? u : forbidden();
}

// ── Login throttling (per account, persisted) ─────────────────────────────────
export async function recordFailedLogin(userId: string): Promise<void> {
  await query(
    `update app_users
        set failed_logins = failed_logins + 1,
            locked_until = case when failed_logins + 1 >= $2 then now() + ($3 || ' milliseconds')::interval else locked_until end
      where id = $1`,
    [userId, MAX_FAILED, String(LOCK_MS)],
  );
}
export async function recordSuccessfulLogin(userId: string): Promise<void> {
  await query(
    `update app_users set failed_logins = 0, locked_until = null, last_login_at = now() where id = $1`,
    [userId],
  );
}
