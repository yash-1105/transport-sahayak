// Abuse guards for routes that may spend Google Maps Platform money.
//
// Paid routes are POST-only (so the CSRF origin check in src/proxy.ts applies),
// validate every input, and are limited per signed-in user (or per client IP
// for guests — guests can report emergencies, so Google features stay open to
// them) on top of the deployment-wide day/month caps in usage.ts.

import { getSessionUser } from "@/lib/server/auth";
import { clientIp, takeToken } from "@/lib/server/rateLimit";

/** True when this caller may make one more `name` request in the window. */
export async function allowPaid(req: Request, name: string, limit: number, windowMs: number): Promise<boolean> {
  // IP bucket always applies (bounds account farming); a user bucket on top.
  if (!takeToken(`g-${name}:ip:${clientIp(req)}`, limit, windowMs)) return false;
  let uid: string | null = null;
  try {
    uid = (await getSessionUser(req))?.id ?? null;
  } catch {
    uid = null;
  }
  return uid ? takeToken(`g-${name}:u:${uid}`, limit, windowMs) : true;
}

export function validPoint(p: unknown): p is { lat: number; lng: number } {
  const q = p as { lat?: unknown; lng?: unknown } | null;
  return (
    !!q &&
    typeof q.lat === "number" &&
    typeof q.lng === "number" &&
    Number.isFinite(q.lat) &&
    Number.isFinite(q.lng) &&
    Math.abs(q.lat) <= 90 &&
    Math.abs(q.lng) <= 180
  );
}

// Service area: Google calls are only made for points inside India's bounding
// box (with margin) — the app serves Assam; this blocks using our key as a
// general-purpose proxy for arbitrary locations worldwide.
export function inServiceArea(p: { lat: number; lng: number }): boolean {
  return p.lat >= 6 && p.lat <= 37.5 && p.lng >= 68 && p.lng <= 98;
}

/** Reads a JSON body with a hard size cap. */
export async function readJson<T>(req: Request, maxBytes = 16_384): Promise<T | null> {
  const len = Number(req.headers.get("content-length") ?? 0);
  if (len > maxBytes) return null;
  try {
    const text = await req.text();
    if (text.length > maxBytes) return null;
    return JSON.parse(text) as T;
  } catch {
    return null;
  }
}
