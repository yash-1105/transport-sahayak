// Ticketed, same-origin WebSocket URLs for the AI voice/chat backends.
//
// Self-hosted (2026-12): the browser reaches the Python backend through the
// stack's own nginx at the SAME origin as the page (/ws/dispatcher, /ws/voice,
// /ws/chat — wss:// automatically when the page is served over HTTPS). Every
// connection (including each reconnect) first obtains a short-lived,
// single-use ticket from /api/ws-ticket, which the backend verifies
// (severity_engine/ws_auth.py). NEXT_PUBLIC_WS_BASE_URL optionally overrides
// the origin (e.g. `ws://localhost:8000` for split local development).

export type WsScope = "dispatcher" | "voice" | "chat";
export type TicketedUrl = { url: string } | { error: "not-configured" | "network" };

function wsBase(): string {
  const override = process.env.NEXT_PUBLIC_WS_BASE_URL;
  if (override) return override.replace(/\/+$/, "");
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}`;
}

export async function ticketedWsUrl(
  path: "/ws/dispatcher" | "/ws/voice" | "/ws/chat",
  scope: WsScope,
  params: Record<string, string> = {},
): Promise<TicketedUrl> {
  let res: Response;
  try {
    res = await fetch("/api/ws-ticket", {
      method: "POST",
      headers: { "content-type": "application/json" },
      credentials: "same-origin",
      cache: "no-store",
      body: JSON.stringify({ scope }),
    });
  } catch {
    return { error: "network" };
  }
  if (res.status === 503) return { error: "not-configured" };
  if (!res.ok) return { error: "network" };
  const { ticket } = (await res.json().catch(() => ({}))) as { ticket?: string };
  if (!ticket) return { error: "network" };
  const qs = new URLSearchParams({ ...params, ticket });
  return { url: `${wsBase()}${path}?${qs.toString()}` };
}
