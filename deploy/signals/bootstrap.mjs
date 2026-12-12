// Idempotent Signals DPG bootstrap for the road_safety network.
//
// Runs INSIDE the pinned signals-api image (mounted to
// /app/apps/api/scripts/ts_bootstrap.mjs by `deploy/ts.sh bootstrap-signals`)
// so it reuses upstream's own `pg` dependency and DB connection env.
//
// Creates — or re-uses on every re-run — exactly the identity tiers documented
// in signals/README.md (2026-07-21 upstream-accurate semantics):
//
//   1. aggregator-dpg            network_service org + service user + key
//                                (upstream seed_service_users.ts, verbatim
//                                 logic) — the caller allowed to mirror
//                                 aggregator orgs.
//   2. Aggregator org            via the OFFICIAL API
//                                POST /api/v1/admin/aggregator/upsert
//                                (type 'aggregator', domains top-level)
//                                → SIGNALS_AGG_ORG_ID
//   3. transport-sahayak-ingest  network_service org; registry/ingestion user
//                                is a member of it (NOT of the aggregator
//                                org — the aggregator tier stays read-only),
//                                onboarded_by_org_id = AGG org (dashboard
//                                attribution) → SIGNALS_REGISTRY_API_KEY
//                                (domain-locks to `responder` on first write)
//   4. control-room participant  member (role service) of the AGG org,
//                                onboarded_by_org_id = AGG org
//                                → SIGNALS_API_KEY (domain-locks to
//                                `control_room` on first incident)
//
// API keys follow better-auth's storage exactly (sha256 → base64url, prefix
// sk_signals_, start = raw[0:6], config_id 'default'). Raw keys are never
// logged: they are written only to the file named by KEYS_OUT (mode 0600 on
// the host, via the wrapper). Existing keys passed in via EXISTING_* env are
// kept when they still verify; otherwise that one user's key is rotated.
import { createHash, randomBytes, randomUUID } from "node:crypto";
import { writeFileSync } from "node:fs";
import pg from "pg";

const PG_URL =
  process.env.POSTGRES_URL ??
  `postgres://${process.env.POSTGRES_USER}:${process.env.POSTGRES_PASSWORD}@${process.env.POSTGRES_HOST}:${process.env.DATABASE_PORT ?? 5432}/${process.env.POSTGRES_DB}`;
const API = (process.env.SIGNALS_INTERNAL_URL ?? "http://signals-api:2742").replace(/\/$/, "");
const KEYS_OUT = process.env.KEYS_OUT ?? "/out/signals-keys.env";

const AGG = {
  external_id: "transport-sahayak",
  name: "Assam Transport Sahayak",
  slug: "assam-transport",
  domains: ["control_room", "responder"],
  metadata: { network: "road_safety", domain: "control_room" },
};

const db = new pg.Client({ connectionString: PG_URL, application_name: "ts-signals-bootstrap" });
const hashKey = (raw) => createHash("sha256").update(raw).digest("base64url");
const log = (m) => console.log(`[bootstrap] ${m}`);

async function ensureOrg(slug, name, type) {
  const r = await db.query("select id, type from organization where slug = $1", [slug]);
  if (r.rows[0]) {
    if (r.rows[0].type !== type) throw new Error(`org ${slug} exists with type ${r.rows[0].type}, expected ${type}`);
    return r.rows[0].id;
  }
  const id = `org_${randomUUID()}`;
  await db.query("insert into organization (id, slug, name, type, created_at) values ($1,$2,$3,$4,now())", [id, slug, name, type]);
  log(`created ${type} org ${slug}`);
  return id;
}

async function ensureUser(email, name, onboardedBy) {
  const r = await db.query('select id from "user" where email = $1', [email]);
  let id = r.rows[0]?.id;
  if (!id) {
    id = `usr_${randomUUID()}`;
    await db.query(
      `insert into "user" (id, email, name, email_verified, created_at, updated_at, terms_accepted, privacy_accepted)
       values ($1,$2,$3,true,now(),now(),true,true)`,
      [id, email, name],
    );
    log(`created user ${email}`);
  }
  if (onboardedBy) {
    await db.query(
      `update "user" set onboarded_by_org_id = $2, onboarded_via = coalesce(onboarded_via,'bulk'),
              onboarded_at = coalesce(onboarded_at, now()), updated_at = now()
        where id = $1 and onboarded_by_org_id is distinct from $2`,
      [id, onboardedBy],
    );
  }
  return id;
}

async function ensureMember(userId, orgId) {
  const r = await db.query("select id, organization_id from member where user_id = $1", [userId]);
  const wrong = r.rows.filter((m) => m.organization_id !== orgId);
  if (wrong.length) throw new Error(`user ${userId} is a member of an unexpected org (${wrong[0].organization_id})`);
  if (r.rows[0]) return;
  await db.query("insert into member (id, organization_id, user_id, role, created_at) values ($1,$2,$3,'service',now())", [
    `mem_${randomUUID()}`,
    orgId,
    userId,
  ]);
}

async function ensureKey(userId, name, existingRaw) {
  if (existingRaw) {
    const r = await db.query("select 1 from apikey where user_id = $1 and key = $2 and enabled = true", [userId, hashKey(existingRaw)]);
    if (r.rows[0]) return { raw: existingRaw, minted: false };
  }
  // No usable key on record for this user → rotate (only this user's keys).
  await db.query("delete from apikey where user_id = $1", [userId]);
  const raw = `sk_signals_${randomBytes(24).toString("hex")}`;
  await db.query(
    `insert into apikey (id, name, key, user_id, reference_id, config_id, start, prefix, enabled, rate_limit_enabled, created_at, updated_at)
     values ($1,$2,$3,$4,$4,'default',$5,'sk_signals_',true,false,now(),now())`,
    [`key_${randomUUID()}`, name, hashKey(raw), userId, raw.slice(0, 6)],
  );
  log(`minted API key for ${name}`);
  return { raw, minted: true };
}

async function waitForApi() {
  for (let i = 0; i < 60; i++) {
    try {
      const r = await fetch(`${API}/`);
      if (r.status < 500) return;
    } catch {}
    await new Promise((r) => setTimeout(r, 2000));
  }
  throw new Error(`Signals API not reachable at ${API}`);
}

await db.connect();
try {
  // 1. Network-service caller for the aggregator mirror.
  const svcOrg = await ensureOrg("aggregator-dpg", "aggregator-dpg (network service)", "network_service");
  const svcUser = await ensureUser("aggregator-dpg-svc@signals.local", "aggregator-dpg", null);
  await ensureMember(svcUser, svcOrg);
  const svcKey = await ensureKey(svcUser, "aggregator-dpg", process.env.EXISTING_SIGNALS_SERVICE_KEY);

  // 2. Aggregator org through the official upsert endpoint.
  await waitForApi();
  const res = await fetch(`${API}/api/v1/admin/aggregator/upsert`, {
    method: "POST",
    headers: { "content-type": "application/json", "x-api-key": svcKey.raw, "x-acting-org-id": svcOrg },
    body: JSON.stringify(AGG),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok || !body.org_id) throw new Error(`aggregator upsert failed: HTTP ${res.status} ${JSON.stringify(body)}`);
  const aggOrg = body.org_id;
  log(`aggregator org ${body.created ? "created" : "present"}: ${aggOrg}`);

  // 3. Registry / ingestion identity (network_service tier, writes only).
  const ingestOrg = await ensureOrg("transport-sahayak-ingest", "Transport Sahayak Ingestion Service", "network_service");
  const regUser = await ensureUser("responder-registry@transport-sahayak.local", "Transport Sahayak Responder Registry", aggOrg);
  await ensureMember(regUser, ingestOrg);
  const regKey = await ensureKey(regUser, "transport-sahayak-registry", process.env.EXISTING_SIGNALS_REGISTRY_API_KEY);

  // 4. Control-room participant (incidents + dispatch actions; dashboard reads).
  const crUser = await ensureUser("control-room@transport-sahayak.local", "Assam Transport Control Room", aggOrg);
  await ensureMember(crUser, aggOrg);
  const crKey = await ensureKey(crUser, "transport-sahayak-control-room", process.env.EXISTING_SIGNALS_API_KEY);

  writeFileSync(
    KEYS_OUT,
    [
      "# Generated by deploy/ts.sh bootstrap-signals — DO NOT COMMIT",
      `SIGNALS_AGG_ORG_ID=${aggOrg}`,
      `SIGNALS_API_KEY=${crKey.raw}`,
      `SIGNALS_REGISTRY_API_KEY=${regKey.raw}`,
      `SIGNALS_SERVICE_ORG_ID=${svcOrg}`,
      `SIGNALS_SERVICE_KEY=${svcKey.raw}`,
      "",
    ].join("\n"),
    { mode: 0o644 }, // inside a 0700 host dir; the wrapper re-saves it 0600
  );
  log(`ok — keys ${[svcKey, regKey, crKey].some((k) => k.minted) ? "updated" : "unchanged"}; written to ${KEYS_OUT}`);
} finally {
  await db.end();
}
