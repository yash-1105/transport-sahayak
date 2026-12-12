// Single choke point for every server-side Google Maps Platform request.
//
//  * reserve() first (switches, breaker, day/month caps) — refused → throws
//    GoogleUnavailable and the caller falls back to the self-hosted stack.
//  * ONE attempt, bounded timeout, never retried.
//  * Identical concurrent requests are coalesced (in-flight de-duplication —
//    one Google call, one charge). Responses are NOT cached afterwards: Google
//    Maps Content may only be cached where the Service Specific Terms allow.
//  * The key travels in the X-Goog-Api-Key header for Routes/Places. The
//    legacy Geocoding web service only accepts `key=` in the query string, so
//    for it the URL is built here and NEVER logged or echoed: log lines carry
//    the API name, HTTP status, Google status string and latency only.

import { LIMITS, serverKey, type GoogleApi } from "./config";
import { recordError, reserve, tripOn, type Refusal } from "./usage";

export class GoogleUnavailable extends Error {
  constructor(
    public readonly reason: Refusal | "http" | "network" | "timeout" | "bad_response",
    public readonly httpStatus?: number,
  ) {
    super(`google unavailable: ${reason}${httpStatus ? ` (${httpStatus})` : ""}`);
  }
}

export interface GoogleRequest {
  api: GoogleApi;
  url: string; // without the key
  method?: "GET" | "POST";
  /** POST JSON body. */
  body?: unknown;
  /** X-Goog-FieldMask — required for Routes / Places (New). */
  fieldMask?: string;
  /** Route Matrix elements (origins × destinations). */
  elements?: number;
  /** Put the key in the `key` query parameter instead of the header (Geocoding). */
  keyInQuery?: boolean;
  /** For APIs that report errors inside a 200 body (Geocoding): return a Google
   *  status string when the body is an error, else null. */
  bodyError?: (json: unknown) => string | null;
}

const inflight = new Map<string, Promise<unknown>>();

export function googleCall<T>(req: GoogleRequest): Promise<T> {
  const key = `${req.api}|${req.url}|${req.fieldMask ?? ""}|${req.body ? JSON.stringify(req.body) : ""}`;
  const existing = inflight.get(key);
  if (existing) return existing as Promise<T>;
  const p = doCall<T>(req).finally(() => inflight.delete(key));
  inflight.set(key, p);
  return p;
}

async function doCall<T>(req: GoogleRequest): Promise<T> {
  const k = serverKey();
  if (!k) throw new GoogleUnavailable("disabled");
  const r = await reserve(req.api, req.elements ?? 0);
  if (!r.ok) throw new GoogleUnavailable(r.reason);

  const headers: Record<string, string> = { Accept: "application/json" };
  if (req.body !== undefined) headers["Content-Type"] = "application/json";
  if (req.fieldMask) headers["X-Goog-FieldMask"] = req.fieldMask;
  let url = req.url;
  if (req.keyInQuery) url += `${url.includes("?") ? "&" : "?"}key=${encodeURIComponent(k)}`;
  else headers["X-Goog-Api-Key"] = k;

  const t0 = Date.now();
  let res: Response;
  try {
    res = await fetch(url, {
      method: req.method ?? (req.body !== undefined ? "POST" : "GET"),
      headers,
      body: req.body !== undefined ? JSON.stringify(req.body) : undefined,
      cache: "no-store",
      signal: AbortSignal.timeout(LIMITS.timeoutMs),
    });
  } catch (e) {
    await recordError(req.api);
    const timeout = (e as Error)?.name === "TimeoutError" || (e as Error)?.name === "AbortError";
    console.warn(`[google] api=${req.api} ${timeout ? "timeout" : "network-error"} ms=${Date.now() - t0}`);
    throw new GoogleUnavailable(timeout ? "timeout" : "network");
  }

  let json: unknown = null;
  try {
    json = await res.json();
  } catch {
    /* handled below */
  }
  const ms = Date.now() - t0;

  if (!res.ok) {
    const err = (json as { error?: { status?: string; message?: string } } | null)?.error;
    const gStatus = err?.status ?? "";
    tripOn(req.api, res.status, gStatus, err?.message ?? "");
    await recordError(req.api);
    console.warn(`[google] api=${req.api} http=${res.status} status=${gStatus || "-"} ms=${ms}`);
    throw new GoogleUnavailable("http", res.status);
  }
  const bodyErr = req.bodyError?.(json) ?? null;
  if (bodyErr) {
    const msg = String((json as { error_message?: string } | null)?.error_message ?? "");
    tripOn(req.api, res.status, bodyErr, msg);
    await recordError(req.api);
    console.warn(`[google] api=${req.api} http=200 status=${bodyErr} ms=${ms}`);
    throw new GoogleUnavailable("http", res.status);
  }
  if (json === null) {
    await recordError(req.api);
    throw new GoogleUnavailable("bad_response", res.status);
  }
  console.info(`[google] api=${req.api} ok ms=${ms}${req.elements ? ` elements=${req.elements}` : ""}`);
  return json as T;
}
