import { timingSafeEqual } from "node:crypto";

// Server-to-server calls from the Python backend (Exotel phone-call services:
// complaint writes, responder/ETA reads) carry BACKEND_INTERNAL_TOKEN in the
// x-internal-token header. Constant-time comparison; never logged.
export function isInternalRequest(req: Request): boolean {
  const expected = process.env.BACKEND_INTERNAL_TOKEN ?? "";
  const got = req.headers.get("x-internal-token") ?? "";
  if (!expected || !got) return false;
  const a = Buffer.from(expected);
  const b = Buffer.from(got);
  return a.length === b.length && timingSafeEqual(a, b);
}
