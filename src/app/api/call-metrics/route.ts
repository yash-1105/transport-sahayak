import { NextResponse } from "next/server";
import { requireOperator } from "@/lib/server/auth";
import { query, queryOne } from "@/lib/server/db";
import { isInternalRequest } from "@/lib/server/internal";
import { rateLimit } from "@/lib/server/rateLimit";

// Post-Call Analytics for the voice dispatcher. POST inserts one call's metrics
// (from ANY caller — capture is global, rate-limited). GET returns the rows +
// computed aggregates, optionally filtered by ?locale=; it is OPERATOR-ONLY,
// enforced server-side (transcripts are sensitive).
//
// HONESTY (Hard Rules): time_to_dispatch_ms is captured client-side as
// ready_at → the actual dispatch moment (the interim ambulance dispatch when a
// call staged one, otherwise the `submitted` event) and never includes the
// post-submit briefing / SOPs / ETAs.

interface MetricRow {
  id: string;
  incident_id: string | null;
  locale: string | null;
  outcome: string | null;
  started_at: string | null;
  ready_at: string | null;
  dispatched_at: string | null;
  ended_at: string | null;
  time_to_dispatch_ms: number | null;
  call_duration_ms: number | null;
  caller_turns: number | null;
  agent_turns: number | null;
  total_turns: number | null;
  questions_asked: number | null;
  productive_turns: number | null;
  fields_collected: unknown;
  reconnects: number | null;
  created_at: string | null;
}

// ── aggregate helpers ─────────────────────────────────────────────────────────
function median(sorted: number[]): number | null {
  if (sorted.length === 0) return null;
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : Math.round((sorted[mid - 1] + sorted[mid]) / 2);
}
function mean(nums: number[]): number | null {
  if (nums.length === 0) return null;
  return Math.round(nums.reduce((a, b) => a + b, 0) / nums.length);
}

function summarize(rows: MetricRow[]) {
  const total = rows.length;
  const dispatched = rows.filter((r) => r.outcome === "dispatched");
  const abandoned = rows.filter((r) => r.outcome === "abandoned");
  const errored = rows.filter((r) => r.outcome === "error");
  // Non-accident helpline calls (facility / scheme / complaint / breakdown) are
  // tracked SEPARATELY and excluded from the accident completion rate — they
  // never dispatch, so counting them was unfairly lowering it.
  const information = rows.filter((r) => r.outcome === "information");
  // Completion is over ACCIDENT calls only: those that either dispatched or were
  // abandoned mid-report (errors are technical; information calls aren't accidents).
  const accidentCalls = dispatched.length + abandoned.length;

  const ttd = dispatched
    .map((r) => r.time_to_dispatch_ms)
    .filter((n): n is number => typeof n === "number" && n >= 0)
    .sort((a, b) => a - b);

  return {
    total_calls: total,
    dispatched: dispatched.length,
    abandoned: abandoned.length,
    errored: errored.length,
    information: information.length,
    accident_calls: accidentCalls,
    dispatch_ready_rate: accidentCalls ? dispatched.length / accidentCalls : null,
    // time-to-dispatch (ms), dispatched calls only
    ttd_median_ms: median(ttd),
    ttd_mean_ms: mean(ttd),
    ttd_min_ms: ttd[0] ?? null,
    ttd_max_ms: ttd[ttd.length - 1] ?? null,
    avg_caller_turns: mean(dispatched.map((r) => r.caller_turns ?? 0)),
    avg_call_duration_ms: mean(rows.map((r) => r.call_duration_ms ?? 0).filter((n) => n > 0)),
  };
}

// Fixed-edge buckets (ms) for the time-to-dispatch distribution / closure curve.
const HIST_EDGES_MS = [0, 30000, 60000, 90000, 120000, 180000, 240000, 300000];
function histogram(rows: MetricRow[]) {
  const vals = rows
    .filter((r) => r.outcome === "dispatched")
    .map((r) => r.time_to_dispatch_ms)
    .filter((n): n is number => typeof n === "number" && n >= 0);
  const buckets = HIST_EDGES_MS.map((lo, i) => {
    const hi = HIST_EDGES_MS[i + 1] ?? Infinity;
    const count = vals.filter((v) => v >= lo && v < hi).length;
    return { lo, hi: hi === Infinity ? null : hi, count };
  });
  return buckets;
}

export async function GET(req: Request) {
  const u = await requireOperator(req);
  if (u instanceof NextResponse) return u;
  const { searchParams } = new URL(req.url);

  // Single-incident lookup (operator ambiguity review drill-down): return the
  // one matching call row INCLUDING its transcript, or { call: null } if the
  // incident had no voice call (SOS/Text reports). Kept as an early return so
  // the aggregate payload below is unaffected.
  const incidentId = searchParams.get("incident_id");
  if (incidentId) {
    const data = await queryOne(
      `select * from voice_call_metrics where incident_id = $1 order by created_at desc limit 1`,
      [incidentId],
    );
    return NextResponse.json({ call: data ?? null });
  }

  const locale = searchParams.get("locale"); // 'en-IN' | 'hi-IN' | null

  // The aggregate list omits the transcript column (fetched per call via
  // /api/call-metrics/[id]) — same payload the UI consumed before.
  const rows = await query<MetricRow & { [k: string]: unknown }>(
    `select id, incident_id, locale, outcome, started_at, ready_at, dispatched_at, ended_at,
            time_to_dispatch_ms, call_duration_ms, caller_turns, agent_turns, total_turns,
            questions_asked, productive_turns, fields_collected, reconnects, created_at
       from voice_call_metrics
      where ($1::text is null or locale = $1)
      order by created_at desc
      limit 5000`,
    [locale],
  );
  const en = rows.filter((r) => r.locale === "en-IN");
  const hi = rows.filter((r) => r.locale === "hi-IN");

  return NextResponse.json({
    calls: rows,
    overall: summarize(rows),
    byLocale: { "en-IN": summarize(en), "hi-IN": summarize(hi) },
    histogram: { overall: histogram(rows), "en-IN": histogram(en), "hi-IN": histogram(hi) },
    hist_edges_ms: HIST_EDGES_MS,
  });
}

export async function POST(req: Request) {
  if (!isInternalRequest(req)) {
    const limited = rateLimit(req, "call-metrics", 20, 10 * 60_000);
    if (limited) return limited;
  }
  let body: Record<string, unknown>;
  try {
    body = await req.json();
  } catch {
    return NextResponse.json({ error: "Invalid JSON" }, { status: 400 });
  }

  // Whitelist columns (the client sends exactly these). All optional/nullable.
  const insert = {
    incident_id: (body.incident_id as string) ?? null,
    locale: (body.locale as string) ?? null,
    outcome: (body.outcome as string) ?? null,
    started_at: (body.started_at as string) ?? null,
    ready_at: (body.ready_at as string) ?? null,
    dispatched_at: (body.dispatched_at as string) ?? null,
    ended_at: (body.ended_at as string) ?? null,
    time_to_dispatch_ms: (body.time_to_dispatch_ms as number) ?? null,
    call_duration_ms: (body.call_duration_ms as number) ?? null,
    caller_turns: (body.caller_turns as number) ?? null,
    agent_turns: (body.agent_turns as number) ?? null,
    total_turns: (body.total_turns as number) ?? null,
    questions_asked: (body.questions_asked as number) ?? null,
    productive_turns: (body.productive_turns as number) ?? null,
    fields_collected: body.fields_collected ?? null,
    reconnects: (body.reconnects as number) ?? 0,
    transcript: body.transcript ?? null,
  };

  const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? Math.round(v) : null);
  const ts = (v: unknown) => (typeof v === "string" && !Number.isNaN(Date.parse(v)) ? v : null);
  const json = (v: unknown) => {
    if (v == null) return null;
    const s = JSON.stringify(v);
    return s.length <= 200_000 ? s : null; // bound transcript size
  };
  try {
    const row = await queryOne<{ id: string }>(
      `insert into voice_call_metrics
         (incident_id, locale, outcome, started_at, ready_at, dispatched_at, ended_at, time_to_dispatch_ms,
          call_duration_ms, caller_turns, agent_turns, total_turns, questions_asked, productive_turns,
          fields_collected, reconnects, transcript)
       values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15::jsonb,$16,$17::jsonb)
       returning id`,
      [
        insert.incident_id ? String(insert.incident_id).slice(0, 100) : null,
        insert.locale ? String(insert.locale).slice(0, 10) : null,
        insert.outcome ? String(insert.outcome).slice(0, 20) : null,
        ts(insert.started_at), ts(insert.ready_at), ts(insert.dispatched_at), ts(insert.ended_at),
        num(insert.time_to_dispatch_ms), num(insert.call_duration_ms), num(insert.caller_turns),
        num(insert.agent_turns), num(insert.total_turns), num(insert.questions_asked),
        num(insert.productive_turns), json(insert.fields_collected), num(insert.reconnects) ?? 0,
        json(insert.transcript),
      ],
    );
    return NextResponse.json(row, { status: 201 });
  } catch (e) {
    return NextResponse.json({ error: (e as Error).message }, { status: 500 });
  }
}
