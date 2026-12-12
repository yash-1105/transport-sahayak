// Google API usage accounting, caps and circuit breaker.
//
//  * reserve(api, units) is called BEFORE every Google request. It refuses when
//    the API is switched off, its breaker is open, or the day/month cap would be
//    exceeded — the caller then uses the self-hosted fallback. A granted
//    reservation is counted immediately (attempts, not just successes: the
//    conservative choice for a spend cap).
//  * route_matrix is capped and recorded in ELEMENTS (origins × destinations),
//    separately from its HTTP request count.
//  * tripOn(api, status, body) opens the breaker on auth / billing / quota
//    errors so a broken key or exhausted quota is not hammered: no retries,
//    no repeated calls until the cool-down passes.
//
// Counters persist in PostgreSQL (google_api_usage, migration 0002) so caps
// survive restarts; if the DB is unreachable an in-memory ledger is used.
// Nothing user-identifying is recorded — only (day, api, counts).

import { getPool, isDbConfigured } from "@/lib/server/db";
import { apiEnabled, caps, GOOGLE_APIS, type GoogleApi } from "./config";

export type Refusal = "disabled" | "breaker" | "cap_day" | "cap_month" | "error";
export type Reservation = { ok: true } | { ok: false; reason: Refusal };

// ── Circuit breaker (per API; single web container) ──────────────────────────
const breaker = new Map<GoogleApi, { until: number; reason: string }>();

export function breakerOpen(api: GoogleApi): { until: number; reason: string } | null {
  const b = breaker.get(api);
  if (!b) return null;
  if (b.until <= Date.now()) {
    breaker.delete(api);
    return null;
  }
  return b;
}

function openBreaker(apis: GoogleApi[], ms: number, reason: string) {
  const until = Date.now() + ms;
  for (const a of apis) breaker.set(a, { until, reason });
  console.warn(`[google] breaker OPEN api=${apis.join(",")} reason=${reason} for=${Math.round(ms / 1000)}s`);
}

const AUTH_COOLDOWN_MS = Number(process.env.GOOGLE_BREAKER_AUTH_MS ?? 30 * 60_000);
const QUOTA_COOLDOWN_MS = Number(process.env.GOOGLE_BREAKER_QUOTA_MS ?? 10 * 60_000);

/**
 * Inspect a failed Google response and open the breaker when retrying cannot
 * help. `statusText` is Google's error status string (e.g. PERMISSION_DENIED,
 * RESOURCE_EXHAUSTED, REQUEST_DENIED, OVER_QUERY_LIMIT) — never the URL.
 */
export function tripOn(api: GoogleApi, httpStatus: number, statusText: string, message = ""): void {
  const s = `${statusText} ${message}`.toLowerCase();
  const billing = s.includes("billing");
  if (billing) {
    // A billing problem affects every server-side API on the project.
    openBreaker(GOOGLE_APIS.filter((a) => a !== "maps_js"), AUTH_COOLDOWN_MS, "billing");
    return;
  }
  if (
    httpStatus === 401 ||
    httpStatus === 403 ||
    /permission_denied|request_denied|api_key_invalid|unauthenticated|not authorized|api key/.test(s)
  ) {
    openBreaker([api], AUTH_COOLDOWN_MS, "auth");
    return;
  }
  if (httpStatus === 429 || /resource_exhausted|over_query_limit|over_daily_limit|quota/.test(s)) {
    openBreaker([api], QUOTA_COOLDOWN_MS, "quota");
  }
}

// ── Ledger ───────────────────────────────────────────────────────────────────
type Row = { requests: number; elements: number; errors: number };
const mem = new Map<string, Row>(); // key `${day}|${api}` — fallback only
const utcDay = (d = new Date()) => d.toISOString().slice(0, 10);
const monthStart = (d = new Date()) => `${d.toISOString().slice(0, 7)}-01`;
const usesElements = (api: GoogleApi) => api === "route_matrix";

let dbBroken = 0; // epoch ms until which we skip the DB after a failure
function dbUsable() {
  return isDbConfigured() && Date.now() > dbBroken;
}

async function totals(api: GoogleApi): Promise<{ day: number; month: number }> {
  const col = usesElements(api) ? "elements" : "requests";
  if (dbUsable()) {
    try {
      const r = await getPool().query<{ day: string | null; month: string | null }>(
        `select coalesce(sum(${col}) filter (where day = $2::date), 0) as day,
                coalesce(sum(${col}), 0) as month
           from google_api_usage where api = $1 and day >= $3::date`,
        [api, utcDay(), monthStart()],
      );
      return { day: Number(r.rows[0]?.day ?? 0), month: Number(r.rows[0]?.month ?? 0) };
    } catch (e) {
      dbBroken = Date.now() + 60_000;
      console.warn(`[google] usage ledger DB unavailable, using memory: ${(e as Error).message}`);
    }
  }
  let day = 0;
  let month = 0;
  const today = utcDay();
  const ms = monthStart();
  for (const [k, v] of mem) {
    const [d, a] = k.split("|");
    if (a !== api || d < ms) continue;
    const n = usesElements(api) ? v.elements : v.requests;
    month += n;
    if (d === today) day += n;
  }
  return { day, month };
}

async function bump(api: GoogleApi, requests: number, elements: number, errors: number): Promise<void> {
  const day = utcDay();
  if (dbUsable()) {
    try {
      await getPool().query(
        `insert into google_api_usage (day, api, requests, elements, errors)
         values ($1::date, $2, $3, $4, $5)
         on conflict (day, api) do update set
           requests = google_api_usage.requests + excluded.requests,
           elements = google_api_usage.elements + excluded.elements,
           errors   = google_api_usage.errors + excluded.errors,
           updated_at = now()`,
        [day, api, requests, elements, errors],
      );
      return;
    } catch (e) {
      dbBroken = Date.now() + 60_000;
      console.warn(`[google] usage ledger DB write failed, using memory: ${(e as Error).message}`);
    }
  }
  const k = `${day}|${api}`;
  const row = mem.get(k) ?? { requests: 0, elements: 0, errors: 0 };
  row.requests += requests;
  row.elements += elements;
  row.errors += errors;
  mem.set(k, row);
}

/**
 * Check switches, breaker and caps, then count the request. `elements` is the
 * matrix element count (origins × destinations) — ignored for other APIs.
 */
export async function reserve(api: GoogleApi, elements = 0): Promise<Reservation> {
  if (!apiEnabled(api)) return { ok: false, reason: "disabled" };
  if (breakerOpen(api)) return { ok: false, reason: "breaker" };
  const units = usesElements(api) ? Math.max(1, elements) : 1;
  const c = caps(api);
  const t = await totals(api);
  if (t.day + units > c.day) return { ok: false, reason: "cap_day" };
  if (t.month + units > c.month) return { ok: false, reason: "cap_month" };
  await bump(api, 1, usesElements(api) ? units : 0, 0);
  return { ok: true };
}

export async function recordError(api: GoogleApi): Promise<void> {
  await bump(api, 0, 0, 1);
}

/** Usage snapshot for operators (/api/maps/usage). Counts only. */
export async function usageSnapshot() {
  const out: Record<string, unknown> = {};
  for (const api of GOOGLE_APIS) {
    const t = await totals(api);
    let errorsToday = 0;
    let requestsToday = 0;
    if (dbUsable()) {
      try {
        const r = await getPool().query<{ requests: number; errors: number }>(
          "select requests, errors from google_api_usage where api = $1 and day = $2::date",
          [api, utcDay()],
        );
        requestsToday = Number(r.rows[0]?.requests ?? 0);
        errorsToday = Number(r.rows[0]?.errors ?? 0);
      } catch {
        /* totals already logged */
      }
    } else {
      const row = mem.get(`${utcDay()}|${api}`);
      requestsToday = row?.requests ?? 0;
      errorsToday = row?.errors ?? 0;
    }
    const b = breakerOpen(api);
    out[api] = {
      enabled: apiEnabled(api),
      unit: usesElements(api) ? "elements" : "requests",
      today: t.day,
      month: t.month,
      requestsToday,
      errorsToday,
      caps: caps(api),
      breaker: b ? { reason: b.reason, until: new Date(b.until).toISOString() } : null,
    };
  }
  return out;
}

/** True when the API can be attempted now (switch on, breaker closed) — no cap check. */
export function available(api: GoogleApi): boolean {
  return apiEnabled(api) && !breakerOpen(api);
}

// Test hook (tests only).
export function __resetGoogleUsageForTests() {
  breaker.clear();
  mem.clear();
}
