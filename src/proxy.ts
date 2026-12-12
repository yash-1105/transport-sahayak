import { NextResponse, type NextRequest } from "next/server";
import { isInternalRequest } from "@/lib/server/internal";

// CSRF defence for every state-changing /api request (Next 16 Proxy — Node
// runtime). The session cookie is SameSite=Lax; on top of that, a POST/PUT/
// PATCH/DELETE must come from this app's own origin (Origin header, or
// Sec-Fetch-Site: same-origin when a browser omits Origin). Server-to-server
// calls from the Python backend (Exotel phone services) authenticate with
// x-internal-token instead. Authorization itself is enforced in each route
// handler (src/lib/server/auth.ts), never here.
const UNSAFE = new Set(["POST", "PUT", "PATCH", "DELETE"]);

function allowedOrigins(req: NextRequest): Set<string> {
  const out = new Set<string>();
  const host = req.headers.get("x-forwarded-host") ?? req.headers.get("host");
  const proto = (req.headers.get("x-forwarded-proto") ?? req.nextUrl.protocol.replace(":", "")).split(",")[0].trim();
  if (host) out.add(`${proto}://${host}`.toLowerCase());
  for (const o of (process.env.APP_ALLOWED_ORIGINS ?? "").split(",")) {
    if (o.trim()) out.add(o.trim().replace(/\/+$/, "").toLowerCase());
  }
  return out;
}

export function proxy(req: NextRequest) {
  if (!UNSAFE.has(req.method)) return NextResponse.next();
  if (isInternalRequest(req)) return NextResponse.next();

  const origin = req.headers.get("origin");
  if (origin) {
    if (allowedOrigins(req).has(origin.toLowerCase())) return NextResponse.next();
  } else if (req.headers.get("sec-fetch-site") === "same-origin") {
    return NextResponse.next();
  }
  return NextResponse.json({ error: "Cross-origin request blocked." }, { status: 403 });
}

export const config = {
  matcher: "/api/:path*",
};
