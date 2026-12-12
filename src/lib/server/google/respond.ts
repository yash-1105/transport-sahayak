import { NextResponse } from "next/server";
import { GoogleUnavailable } from "./client";

// Uniform JSON responses for the Google-backed routes: always HTTP 200 with a
// `source` discriminator so the UI degrades gracefully (mirrors the Signals
// routes' convention). Google content is never cacheable by intermediaries.
const NO_STORE = { "cache-control": "no-store" };

export function googleOk(payload: Record<string, unknown>) {
  return NextResponse.json({ source: "google", attribution: "Google Maps", ...payload }, { headers: NO_STORE });
}

export function googleUnavailable(reason: string) {
  return NextResponse.json({ source: "unavailable", reason }, { headers: NO_STORE });
}

export function fromError(e: unknown) {
  return googleUnavailable(e instanceof GoogleUnavailable ? e.reason : "error");
}

export function badRequest(msg: string) {
  return NextResponse.json({ error: msg }, { status: 400, headers: NO_STORE });
}

export function tooMany() {
  return NextResponse.json(
    { source: "unavailable", reason: "rate_limited", error: "Too many lookups — please wait a few minutes." },
    { status: 429, headers: { ...NO_STORE, "retry-after": "120" } },
  );
}
