import { createHmac, randomBytes } from "node:crypto";
import { NextResponse } from "next/server";
import { getSessionUser } from "@/lib/server/auth";
import { rateLimit, takeToken } from "@/lib/server/rateLimit";

// Mints a short-lived, single-use ticket for the browser-facing AI WebSockets
// (/ws/voice, /ws/dispatcher, /ws/chat) — verified by severity_engine/ws_auth.py.
// Guests may use the voice/chat features (reporting is not tied to an
// account), so no sign-in is required; abuse protection is this route's
// same-origin requirement (src/proxy.ts) + per-IP rate limit + 60 s ticket TTL.
const SCOPES = new Set(["voice", "dispatcher", "chat"]);
const TTL_S = 60;

// Deployment-wide budget on top of the per-IP limit: every ticket opens a paid
// Novita/Sarvam session, so a public URL must not allow unbounded spend even
// from many IPs. Override with WS_TICKET_GLOBAL_PER_HOUR.
const GLOBAL_PER_HOUR = Number(process.env.WS_TICKET_GLOBAL_PER_HOUR ?? "600") || 600;

export async function POST(req: Request) {
  const limited = rateLimit(req, "ws-ticket", 30, 10 * 60_000);
  if (limited) return limited;
  if (!takeToken("ws-ticket:global", GLOBAL_PER_HOUR, 60 * 60_000)) {
    return NextResponse.json(
      { error: "Voice and chat are at capacity right now — please try again later." },
      { status: 429, headers: { "retry-after": "300" } },
    );
  }
  const secret = process.env.WS_TICKET_SECRET;
  if (!secret) return NextResponse.json({ error: "Voice services are not configured." }, { status: 503 });

  const body = await req.json().catch(() => ({}));
  const scope = typeof body.scope === "string" ? body.scope : "";
  if (!SCOPES.has(scope)) return NextResponse.json({ error: "Unknown scope" }, { status: 400 });

  const user = await getSessionUser(req).catch(() => null);
  const payload = {
    scope,
    exp: Math.floor(Date.now() / 1000) + TTL_S,
    nonce: randomBytes(16).toString("base64url"),
    ...(user ? { sub: user.id } : {}),
  };
  const b = Buffer.from(JSON.stringify(payload)).toString("base64url");
  const sig = createHmac("sha256", secret).update(b).digest("base64url");
  return NextResponse.json({ ticket: `${b}.${sig}` }, { headers: { "cache-control": "no-store" } });
}
