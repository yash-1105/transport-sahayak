// Applies db/migrations/*.sql in filename order, once each, recording them in
// schema_migrations (idempotent; each file runs in its own transaction).
// Uses DATABASE_URL. Run by the web container on start (deploy/web-entrypoint.sh)
// and available as `npm run db:migrate`.
import { readdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import pg from "pg";

const dir = process.env.MIGRATIONS_DIR ?? join(dirname(fileURLToPath(import.meta.url)), "..", "db", "migrations");
const client = new pg.Client({ connectionString: process.env.DATABASE_URL, application_name: "ts-migrate" });

await client.connect();
try {
  // Serialise concurrent runners (e.g. two containers starting at once).
  await client.query("select pg_advisory_lock(727274)");
  await client.query(`create table if not exists schema_migrations (
    filename text primary key, applied_at timestamptz not null default now())`);
  const done = new Set((await client.query("select filename from schema_migrations")).rows.map((r) => r.filename));
  const files = readdirSync(dir).filter((f) => /^\d+_.*\.sql$/.test(f)).sort();
  let applied = 0;
  for (const f of files) {
    if (done.has(f)) continue;
    const sql = readFileSync(join(dir, f), "utf8");
    await client.query("begin");
    try {
      await client.query(sql);
      await client.query("insert into schema_migrations (filename) values ($1)", [f]);
      await client.query("commit");
      applied += 1;
      console.log(`[migrate] applied ${f}`);
    } catch (e) {
      await client.query("rollback");
      throw new Error(`${f}: ${e.message}`);
    }
  }
  console.log(`[migrate] ok — ${applied} applied, ${files.length - applied} already present`);
} finally {
  await client.query("select pg_advisory_unlock(727274)").catch(() => {});
  await client.end();
}
