import { NextResponse } from "next/server";

// Fixed-window, in-memory rate limiter (single web container — adequate for
// this deployment; nginx adds a second, coarser limit in front). Keyed by
// client IP (nginx sets X-Real-IP; only nginx can reach the web container).
type Bucket = { count: number; resetAt: number };
const buckets = new Map<string, Bucket>();
let lastSweep = Date.now();

export function clientIp(req: Request): string {
  const h = req.headers;
  return (
    h.get("x-real-ip") ||
    h.get("x-forwarded-for")?.split(",")[0]?.trim() ||
    "unknown"
  );
}

/** Returns true if the action identified by `key` is still within `limit`. */
export function takeToken(key: string, limit: number, windowMs: number): boolean {
  const now = Date.now();
  if (now - lastSweep > 60_000) {
    for (const [k, b] of buckets) if (b.resetAt <= now) buckets.delete(k);
    lastSweep = now;
  }
  const b = buckets.get(key);
  if (!b || b.resetAt <= now) {
    buckets.set(key, { count: 1, resetAt: now + windowMs });
    return true;
  }
  b.count += 1;
  return b.count <= limit;
}

/** Route-handler convenience: a 429 response when over the limit, else null. */
export function rateLimit(req: Request, name: string, limit: number, windowMs: number): NextResponse | null {
  if (takeToken(`${name}:${clientIp(req)}`, limit, windowMs)) return null;
  return NextResponse.json(
    { error: "Too many requests — please wait a moment and try again." },
    { status: 429, headers: { "retry-after": String(Math.ceil(windowMs / 1000)) } },
  );
}
