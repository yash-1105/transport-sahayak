import { Pool, types, type PoolClient, type QueryResultRow } from "pg";

// Single PostgreSQL pool for the Next.js server (replaces the Supabase clients).
// The browser NEVER talks to the database: every read/write goes through an
// /api route that enforces ownership / operator permissions itself (the role
// Supabase RLS used to play).
//
// DATE columns are returned as their 'YYYY-MM-DD' text (what Supabase's REST
// API returned), not as JS Date objects shifted by the server timezone.
types.setTypeParser(1082, (v: string) => v);

let pool: Pool | null = null;

export function isDbConfigured(): boolean {
  return !!(process.env.DATABASE_URL || process.env.PGHOST);
}

export function getPool(): Pool {
  if (!pool) {
    pool = new Pool({
      connectionString: process.env.DATABASE_URL,
      max: Number(process.env.PG_POOL_MAX ?? 10),
      idleTimeoutMillis: 30_000,
      connectionTimeoutMillis: 5_000,
      statement_timeout: 15_000,
      application_name: "transport-sahayak-web",
    });
    pool.on("error", (err) => console.error("[db] idle client error:", err.message));
  }
  return pool;
}

export async function query<T extends QueryResultRow = QueryResultRow>(
  text: string,
  params: unknown[] = [],
): Promise<T[]> {
  const res = await getPool().query<T>(text, params);
  return res.rows;
}

export async function queryOne<T extends QueryResultRow = QueryResultRow>(
  text: string,
  params: unknown[] = [],
): Promise<T | null> {
  const rows = await query<T>(text, params);
  return rows[0] ?? null;
}

export async function withTransaction<T>(fn: (c: PoolClient) => Promise<T>): Promise<T> {
  const client = await getPool().connect();
  try {
    await client.query("BEGIN");
    const out = await fn(client);
    await client.query("COMMIT");
    return out;
  } catch (e) {
    await client.query("ROLLBACK").catch(() => {});
    throw e;
  } finally {
    client.release();
  }
}
