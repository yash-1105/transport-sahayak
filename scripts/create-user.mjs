// Provision (or update) an account with a given role — the ONLY way to create
// an operator / admin (public signup always creates citizens).
//
//   docker compose exec -T web node scripts/create-user.mjs \
//       --email ops@example.org --role operator [--name "Duty Officer"]
//   (then type the password; or pipe it on stdin — never pass it as an argument)
//
// Idempotent: an existing account gets the new role (and password, if one is
// given), and its sessions are revoked so the change applies immediately.
// Password hashing matches src/lib/server/auth.ts exactly (scrypt N=2^15,r=8,p=1).
import { randomBytes, scryptSync } from "node:crypto";
import { createInterface } from "node:readline";
import pg from "pg";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, a, i, arr) => (a.startsWith("--") ? [...acc, [a.slice(2), arr[i + 1]]] : acc), []),
);
const email = String(args.email ?? "").trim().toLowerCase();
const role = String(args.role ?? "operator");
const name = args.name ? String(args.name) : null;
if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email) || !["citizen", "operator", "admin"].includes(role)) {
  console.error("usage: create-user.mjs --email <email> --role citizen|operator|admin [--name <name>]  (password on stdin)");
  process.exit(2);
}

async function readPassword() {
  if (process.stdin.isTTY) process.stderr.write("Password (min 12 chars for staff accounts): ");
  const rl = createInterface({ input: process.stdin, terminal: false });
  for await (const line of rl) {
    rl.close();
    return line.replace(/\r?\n$/, "");
  }
  return "";
}

const password = await readPassword();
const minLen = role === "citizen" ? 8 : 12;
if (password.length < minLen) {
  console.error(`password must be at least ${minLen} characters`);
  process.exit(2);
}
const N = 1 << 15, r = 8, p = 1;
const salt = randomBytes(16);
const key = scryptSync(password.normalize("NFKC"), salt, 64, { N, r, p, maxmem: 128 * 1024 * 1024 });
const hash = `scrypt$${N}$${r}$${p}$${salt.toString("base64")}$${key.toString("base64")}`;

const client = new pg.Client({ connectionString: process.env.DATABASE_URL, application_name: "ts-create-user" });
await client.connect();
try {
  await client.query("begin");
  const res = await client.query(
    `insert into app_users (email, password_hash, full_name, role)
     values ($1, $2, $3, $4)
     on conflict (email) do update
       set password_hash = excluded.password_hash, role = excluded.role,
           full_name = coalesce(excluded.full_name, app_users.full_name),
           disabled = false, failed_logins = 0, locked_until = null, updated_at = now()
     returning id, (xmax = 0) as inserted`,
    [email, hash, name, role],
  );
  const { id, inserted } = res.rows[0];
  await client.query(`insert into profiles (id, full_name) values ($1, $2) on conflict (id) do nothing`, [id, name]);
  await client.query(`delete from app_sessions where user_id = $1`, [id]);
  await client.query("commit");
  console.log(`${inserted ? "created" : "updated"} ${role} account ${email}`);
} catch (e) {
  await client.query("rollback").catch(() => {});
  console.error("failed:", e.message);
  process.exitCode = 1;
} finally {
  await client.end();
}
