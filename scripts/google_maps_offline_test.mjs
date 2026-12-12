#!/usr/bin/env node
// Offline, deterministic tests for the Google Maps Platform server layer
// (src/lib/server/google/* + the /api/routes, /api/places, /api/geocode and
// /api/maps handlers). NO network: global fetch is replaced by a scripted mock
// that fails the test on any unexpected URL, so these tests can never spend
// Google (or any other) credits.
//
//   node scripts/google_maps_offline_test.mjs
//
// Implementation: the TypeScript sources are transpiled on the fly with the
// project's own `typescript` package into a temp dir (imports rewritten; the DB
// pool and session auth are replaced by in-memory stubs), then imported.

import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { createRequire } from "node:module";
import assert from "node:assert/strict";

const REPO = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(join(REPO, "package.json"));
const ts = require("typescript");
const OUT = mkdtempSync(join(tmpdir(), "ts-gmaps-test-"));

const FILES = [
  "src/lib/server/google/config.ts",
  "src/lib/server/google/usage.ts",
  "src/lib/server/google/client.ts",
  "src/lib/server/google/routes.ts",
  "src/lib/server/google/places.ts",
  "src/lib/server/google/geocode.ts",
  "src/lib/server/google/guard.ts",
  "src/lib/server/google/respond.ts",
  "src/lib/server/routing.ts",
  "src/lib/server/rateLimit.ts",
  "src/lib/server/internal.ts",
  "src/app/api/routes/matrix/route.ts",
  "src/app/api/routes/single/route.ts",
  "src/app/api/places/nearby/route.ts",
  "src/app/api/places/details/route.ts",
  "src/app/api/places/match/route.ts",
  "src/app/api/places/search/route.ts",
  "src/app/api/geocode/reverse/route.ts",
  "src/app/api/maps/session/route.ts",
];
const STUBS = {
  "@/lib/server/db": `export const isDbConfigured = () => false; export const getPool = () => { throw new Error("no db in tests"); };`,
  "@/lib/server/auth": `export async function getSessionUser() { return globalThis.__testUser ?? null; }
    export async function requireOperator() { return { id: "op" }; }`,
};
const NEXT_SERVER = pathToFileURL(require.resolve("next/server")).href;

function outPath(srcRel) {
  return join(OUT, srcRel.replace(/\.tsx?$/, ".mjs"));
}
function rewrite(code, fromRel) {
  return code.replace(/(from\s+|import\s*\()(["'])([^"']+)\2/g, (m, pre, q, spec) => {
    if (spec === "next/server") return `${pre}${q}${NEXT_SERVER}${q}`;
    if (STUBS[spec]) return `${pre}${q}${pathToFileURL(join(OUT, "stubs", spec.replace(/[@/]/g, "_") + ".mjs")).href}${q}`;
    let target = null;
    if (spec.startsWith("@/")) target = `src/${spec.slice(2)}`;
    else if (spec.startsWith(".")) target = relative(REPO, resolve(REPO, dirname(fromRel), spec));
    if (!target) return m;
    return `${pre}${q}${pathToFileURL(join(OUT, target + ".mjs")).href}${q}`;
  });
}
mkdirSync(join(OUT, "stubs"), { recursive: true });
for (const [spec, code] of Object.entries(STUBS)) writeFileSync(join(OUT, "stubs", spec.replace(/[@/]/g, "_") + ".mjs"), code);
for (const rel of FILES) {
  const src = readFileSync(join(REPO, rel), "utf8");
  const js = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
    fileName: rel,
  }).outputText;
  mkdirSync(dirname(outPath(rel)), { recursive: true });
  writeFileSync(outPath(rel), rewrite(js, rel));
}
const load = (rel) => import(pathToFileURL(outPath(rel)).href);

// ── fetch mock ───────────────────────────────────────────────────────────────
const calls = [];
let script = [];
globalThis.fetch = async (url, init = {}) => {
  const u = String(url);
  calls.push({ url: u, init });
  const step = script.shift();
  if (!step) throw new Error(`unexpected fetch: ${u.replace(/key=[^&]+/, "key=***")}`);
  if (step.match && !step.match.test(u)) throw new Error(`fetch ${u} did not match ${step.match}`);
  if (step.throw) throw step.throw;
  return new Response(JSON.stringify(step.json ?? {}), { status: step.status ?? 200, headers: { "content-type": "application/json" } });
};
const expect = (...steps) => {
  script = steps;
  calls.length = 0;
};
const done = () => assert.equal(script.length, 0, `unused mock steps: ${script.length}`);

// Silence the module's own info/warn logging (but keep it inspectable).
const logs = [];
console.info = (...a) => logs.push(a.join(" "));
console.warn = (...a) => logs.push(a.join(" "));

const env = (o) => {
  for (const [k, v] of Object.entries(o)) {
    if (v === undefined) delete process.env[k];
    else process.env[k] = v;
  }
};
const SERVER_KEY = "test-server-key-0123456789";
env({
  GOOGLE_MAPS_SERVER_KEY: SERVER_KEY,
  NEXT_PUBLIC_GOOGLE_MAPS_BROWSER_KEY: "test-browser-key",
  OSRM_URL: "http://osrm.test",
  NOMINATIM_URL: "http://nominatim.test",
  BACKEND_INTERNAL_TOKEN: "internal-token",
});

const usage = await load("src/lib/server/google/usage.ts");
const client = await load("src/lib/server/google/client.ts");
const routes = await load("src/lib/server/google/routes.ts");
const places = await load("src/lib/server/google/places.ts");
const geocode = await load("src/lib/server/google/geocode.ts");
const config = await load("src/lib/server/google/config.ts");

let passed = 0;
const failures = [];
async function test(name, fn) {
  usage.__resetGoogleUsageForTests();
  script = [];
  calls.length = 0;
  try {
    await fn();
    passed++;
    process.stdout.write(`  ✓ ${name}\n`);
  } catch (e) {
    failures.push(name);
    process.stdout.write(`  ✗ ${name}\n    ${e.stack?.split("\n").slice(0, 3).join("\n    ")}\n`);
  }
}
let ipSeq = 0;
const req = (url, body, headers = {}) =>
  new Request(url, {
    method: "POST",
    headers: { "content-type": "application/json", "x-real-ip": `10.9.${Math.floor(ipSeq / 250)}.${ipSeq++ % 250}`, ...headers },
    body: JSON.stringify(body),
  });

console.log("Google Maps Platform — offline tests");

// ── Pure helpers ─────────────────────────────────────────────────────────────
await test("decodePolyline matches Google's reference vector", () => {
  const pts = routes.decodePolyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@");
  assert.deepEqual(pts, [
    [38.5, -120.2],
    [40.7, -120.95],
    [43.252, -126.453],
  ]);
});
await test("parseDuration handles '123s' / '12.6s' and rejects junk", () => {
  assert.equal(routes.parseDuration("123s"), 123);
  assert.equal(routes.parseDuration("12.6s"), 13);
  assert.ok(Number.isNaN(routes.parseDuration("12m")));
  assert.ok(Number.isNaN(routes.parseDuration(undefined)));
});
await test("parseMatrix keeps ROUTE_EXISTS elements only, sorted by origin", () => {
  const r = routes.parseMatrix([
    { originIndex: 2, destinationIndex: 0, duration: "600s", distanceMeters: 5000, condition: "ROUTE_EXISTS" },
    { originIndex: 0, destinationIndex: 0, duration: "300s", distanceMeters: 2500, condition: "ROUTE_EXISTS" },
    { originIndex: 1, destinationIndex: 0, condition: "ROUTE_NOT_FOUND" },
    { originIndex: 3, destinationIndex: 0, duration: "1s", distanceMeters: 1, condition: "ROUTE_EXISTS", status: { code: 3 } },
  ]);
  assert.deepEqual(r, [
    { originIndex: 0, distanceMeters: 2500, durationSec: 300 },
    { originIndex: 2, distanceMeters: 5000, durationSec: 600 },
  ]);
});
await test("pickAddress skips plus codes and trims ', India' + PIN", () => {
  assert.equal(
    geocode.pickAddress([
      { formatted_address: "4V7P+QF Guwahati, Assam, India", types: ["plus_code"] },
      { formatted_address: "GS Road, Ganeshguri, Guwahati, Assam 781006, India", types: ["route"] },
    ]),
    "GS Road, Ganeshguri, Guwahati, Assam",
  );
  assert.equal(geocode.pickAddress([]), null);
  // plus-code-prefixed locality first, road-level result later → the road wins
  assert.equal(
    geocode.pickAddress([
      { formatted_address: "4QVQ+8XV, Dispur, Guwahati, Assam 781006, India", types: ["establishment"] },
      { formatted_address: "Last Gate, GS Rd, Ganeshguri, Guwahati, Assam 781006, India", types: ["route"] },
      { formatted_address: "Guwahati, Assam, India", types: ["locality"] },
    ]),
    "Last Gate, GS Rd, Ganeshguri, Guwahati, Assam",
  );
});
await test("towing results require a towing/recovery/crane name; hospitals exclude pharmacies/clinics; permanently closed dropped", () => {
  const P = (name, primaryType = null, businessStatus = "OPERATIONAL") => ({ id: "x".repeat(20), name, address: null, lat: 26, lng: 91, primaryType, businessStatus, googleMapsUri: null });
  assert.deepEqual(
    places.filterCategory("towing", [P("Sharma Towing Service"), P("Ganesh Car Wash"), P("Hydra Crane Recovery"), P("City Motors")]).map((p) => p.name),
    ["Sharma Towing Service", "Hydra Crane Recovery"],
  );
  assert.deepEqual(
    places.filterCategory("hospital", [P("GMCH", "hospital"), P("Apollo Pharmacy", "pharmacy"), P("Dr X Clinic", "doctor"), P("Old Hosp", "hospital", "CLOSED_PERMANENTLY"),
      P("Nerve specialist", "hospital"), P("Dr. Hazarika", "hospital"), P("City Diagnostics", "hospital"), P("Down Town Hospital", "hospital"), P("Drishti Nursing Home", "hospital")]).map((p) => p.name),
    ["GMCH", "Down Town Hospital", "Drishti Nursing Home"],
  );
});
await test("place IDs are validated (no path injection into the details URL)", () => {
  assert.ok(places.validPlaceId("ChIJN1t_tDeuEmsRUsoyG83frY4"));
  assert.ok(!places.validPlaceId("../v1/places:searchText"));
  assert.ok(!places.validPlaceId("abc"));
  assert.ok(!places.validPlaceId(42));
});

// ── Client: key handling, masks, no retries, breaker ────────────────────────
await test("Routes call: key in X-Goog-Api-Key header (not URL), explicit field mask, TRAFFIC_AWARE, no departureTime, no retry", async () => {
  expect({ match: /computeRoutes$/, json: { routes: [{ duration: "900s", distanceMeters: 7200, polyline: { encodedPolyline: "_p~iF~ps|U_ulLnnqC" } }] } });
  const r = await new routes.GoogleRoutesProvider().route({ lat: 26.14, lng: 91.73 }, { lat: 26.18, lng: 91.75 });
  done();
  assert.equal(r.durationSec, 900);
  assert.equal(r.coords.length, 2);
  const c = calls[0];
  assert.ok(!c.url.includes(SERVER_KEY), "key must not be in the URL");
  assert.equal(c.init.headers["X-Goog-Api-Key"], SERVER_KEY);
  assert.equal(c.init.headers["X-Goog-FieldMask"], "routes.duration,routes.distanceMeters,routes.polyline.encodedPolyline");
  const body = JSON.parse(c.init.body);
  assert.equal(body.routingPreference, "TRAFFIC_AWARE");
  assert.equal(body.departureTime, undefined);
  assert.equal(body.travelMode, "DRIVE");
});
await test("Matrix: ≤ GOOGLE_MATRIX_MAX_ORIGINS origins, elements recorded separately from requests", async () => {
  const origins = Array.from({ length: 12 }, (_, i) => ({ lat: 26.1 + i / 100, lng: 91.7 }));
  expect({ match: /computeRouteMatrix$/, json: [{ originIndex: 0, destinationIndex: 0, duration: "60s", distanceMeters: 900, condition: "ROUTE_EXISTS" }] });
  await new routes.GoogleRoutesProvider().matrix(origins, { lat: 26.2, lng: 91.75 });
  done();
  const body = JSON.parse(calls[0].init.body);
  assert.equal(body.origins.length, config.LIMITS.matrixMaxOrigins);
  assert.equal(calls[0].init.headers["X-Goog-FieldMask"], "originIndex,destinationIndex,duration,distanceMeters,status,condition");
  const snap = await usage.usageSnapshot();
  assert.equal(snap.route_matrix.today, 10, "elements");
  assert.equal(snap.route_matrix.requestsToday, 1, "requests");
});
await test("403 PERMISSION_DENIED opens the breaker: the next call is refused WITHOUT a request", async () => {
  expect({ status: 403, json: { error: { status: "PERMISSION_DENIED", message: "API key not authorized" } } });
  await assert.rejects(new routes.GoogleRoutesProvider().route({ lat: 26.1, lng: 91.7 }, { lat: 26.2, lng: 91.8 }), (e) => e.reason === "http");
  expect(); // no fetch allowed
  await assert.rejects(new routes.GoogleRoutesProvider().route({ lat: 26.1, lng: 91.7 }, { lat: 26.2, lng: 91.8 }), (e) => e.reason === "breaker");
  assert.equal(calls.length, 0);
  assert.ok(logs.some((l) => l.includes("breaker OPEN") && l.includes("auth")));
  assert.ok(!logs.some((l) => l.includes(SERVER_KEY)), "key never logged");
});
await test("429 RESOURCE_EXHAUSTED opens the breaker (quota) for that API only", async () => {
  expect({ status: 429, json: { error: { status: "RESOURCE_EXHAUSTED" } } });
  await assert.rejects(places.nearbySearch("hospital", { lat: 26.14, lng: 91.73 }, 5000, 10));
  assert.ok(usage.breakerOpen("places_nearby"));
  assert.equal(usage.breakerOpen("routes"), null);
});
await test("billing error opens the breaker for every server-side API", async () => {
  expect({ status: 403, json: { error: { status: "PERMISSION_DENIED", message: "This API project is not authorized... Billing has not been enabled" } } });
  await assert.rejects(geocode.googleReverseGeocode(26.14, 91.73).catch((e) => { throw e; }));
  for (const api of ["routes", "route_matrix", "places_nearby", "places_details", "geocoding"]) assert.ok(usage.breakerOpen(api), api);
});
await test("Geocoding: key only in query (legacy API) and REQUEST_DENIED in a 200 body trips the breaker", async () => {
  expect({ match: /maps\/api\/geocode\/json/, json: { status: "REQUEST_DENIED", error_message: "The provided API key is invalid." } });
  await assert.rejects(geocode.googleReverseGeocode(26.14, 91.73));
  assert.ok(calls[0].url.includes(`key=${SERVER_KEY}`));
  assert.ok(usage.breakerOpen("geocoding"));
  assert.ok(!logs.some((l) => l.includes(SERVER_KEY)), "URL with key never logged");
});
await test("Geocoding ZERO_RESULTS is not an error (null, no breaker)", async () => {
  expect({ json: { status: "ZERO_RESULTS", results: [] } });
  assert.equal(await geocode.googleReverseGeocode(26.14, 91.73), null);
  assert.equal(usage.breakerOpen("geocoding"), null);
});
await test("Daily cap refuses further calls without contacting Google", async () => {
  env({ GOOGLE_CAP_PLACES_DETAILS_DAY: "2" });
  const ok = { json: { id: "ChIJN1t_tDeuEmsRUsoyG83frY4", displayName: { text: "X" }, location: { latitude: 26, longitude: 91 } } };
  expect(ok, ok);
  await places.placeDetails("ChIJN1t_tDeuEmsRUsoyG83frY4");
  await places.placeDetails("ChIJN1t_tDeuEmsRUsoyG83frY4");
  done();
  await assert.rejects(places.placeDetails("ChIJN1t_tDeuEmsRUsoyG83frY4"), (e) => e.reason === "cap_day");
  assert.equal(calls.length, 2);
  env({ GOOGLE_CAP_PLACES_DETAILS_DAY: undefined });
});
await test("Per-API switch off → refused before any request", async () => {
  env({ GOOGLE_PLACES_ENABLED: "false" });
  expect();
  await assert.rejects(places.nearbySearch("police", { lat: 26.14, lng: 91.73 }, 5000, 10), (e) => e.reason === "disabled");
  env({ GOOGLE_PLACES_ENABLED: undefined });
});
await test("Identical concurrent requests are coalesced into ONE Google call", async () => {
  expect({ json: { places: [] } });
  await Promise.all([1, 2, 3].map(() => places.nearbySearch("pharmacy", { lat: 26.14, lng: 91.73 }, 5000, 10)));
  done();
  assert.equal(calls.length, 1);
});
await test("Nearby search (hospital): Pro field mask only, bounded radius/results, primary-type match, POPULARITY ranking", async () => {
  expect({ match: /places:searchNearby$/, json: { places: [{ id: "ChIJN1t_tDeuEmsRUsoyG83frY4", displayName: { text: "GMCH" }, location: { latitude: 26.15, longitude: 91.77 }, primaryType: "hospital" }] } });
  const r = await places.nearbySearch("hospital", { lat: 26.14, lng: 91.73 }, 999_999, 99);
  const mask = calls[0].init.headers["X-Goog-FieldMask"];
  assert.ok(!/Phone|OpeningHours|rating/.test(mask), mask);
  const body = JSON.parse(calls[0].init.body);
  assert.equal(body.locationRestriction.circle.radius, config.LIMITS.nearbyMaxRadiusM);
  assert.equal(body.maxResultCount, config.LIMITS.nearbyMaxResults);
  assert.deepEqual(body.includedPrimaryTypes, ["hospital"]);
  assert.equal(body.includedTypes, undefined);
  assert.equal(body.rankPreference, "POPULARITY");
  assert.equal(r[0].name, "GMCH");
});
await test("Mechanics keep includedTypes + DISTANCE ranking", async () => {
  expect({ match: /searchNearby$/, json: { places: [] } });
  await places.nearbySearch("mechanic", { lat: 26.14, lng: 91.73 }, 5000, 10);
  const body = JSON.parse(calls[0].init.body);
  assert.deepEqual(body.includedTypes, ["car_repair"]);
  assert.equal(body.rankPreference, "DISTANCE");
});
await test("Towing uses Text Search (no Google place type exists) with the same Pro mask", async () => {
  expect({ match: /places:searchText$/, json: { places: [] } });
  await places.nearbySearch("towing", { lat: 26.14, lng: 91.73 }, 5000, 10);
  const body = JSON.parse(calls[0].init.body);
  assert.equal(body.textQuery, "vehicle towing service");
  assert.ok(body.locationBias.circle);
});
await test("Registry match uses the IDs-only Text Search mask (free SKU) before details", async () => {
  expect({ match: /searchText$/, json: { places: [{ id: "ChIJN1t_tDeuEmsRUsoyG83frY4" }] } });
  assert.equal(await places.findPlaceId("GMCH", { lat: 26.15, lng: 91.77 }), "ChIJN1t_tDeuEmsRUsoyG83frY4");
  assert.equal(calls[0].init.headers["X-Goog-FieldMask"], "places.id");
});
await test("Place details: Enterprise fields requested only here; missing phone stays null", async () => {
  expect({ match: /places\/ChIJ/, json: { id: "ChIJN1t_tDeuEmsRUsoyG83frY4", displayName: { text: "Fuel" }, location: { latitude: 26, longitude: 91 }, businessStatus: "OPERATIONAL" } });
  const d = await places.placeDetails("ChIJN1t_tDeuEmsRUsoyG83frY4");
  assert.ok(calls[0].init.headers["X-Goog-FieldMask"].includes("nationalPhoneNumber"));
  assert.equal(d.nationalPhoneNumber, null);
  assert.equal(d.internationalPhoneNumber, null);
  assert.equal(d.openNow, null);
});

// ── Route handlers ───────────────────────────────────────────────────────────
const matrixRoute = await load("src/app/api/routes/matrix/route.ts");
const singleRoute = await load("src/app/api/routes/single/route.ts");
const nearbyRoute = await load("src/app/api/places/nearby/route.ts");
const reverseRoute = await load("src/app/api/geocode/reverse/route.ts");
const sessionRoute = await load("src/app/api/maps/session/route.ts");
const OSRM_TABLE = { code: "Ok", durations: [[600], [900]], distances: [[5000], [8000]] };
const O2 = [{ lat: 26.14, lng: 91.73 }, { lat: 26.16, lng: 91.76 }];
const DEST = { lat: 26.18, lng: 91.75 };

await test("/api/routes/matrix provider=google → Google traffic-aware + independent OSRM alongside", async () => {
  // OSRM starts first (in parallel), then Google.
  expect({ match: /osrm\.test\/table/, json: OSRM_TABLE }, { match: /computeRouteMatrix/, json: [
    { originIndex: 0, destinationIndex: 0, duration: "700s", distanceMeters: 5100, condition: "ROUTE_EXISTS" },
    { originIndex: 1, destinationIndex: 0, duration: "1200s", distanceMeters: 8100, condition: "ROUTE_EXISTS" },
  ] });
  const res = await matrixRoute.POST(req("http://t/api/routes/matrix", { origins: O2, destination: DEST, provider: "google" }));
  const d = await res.json();
  done();
  assert.equal(d.source, "google_routes");
  assert.equal(d.trafficAware, true);
  assert.equal(d.results[0].durationSec, 700);
  assert.equal(d.independent[0].durationSec, 600);
});
await test("/api/routes/matrix Google failure → OSRM fallback, labelled not traffic-aware", async () => {
  expect({ match: /osrm/, json: OSRM_TABLE }, { match: /computeRouteMatrix/, status: 500, json: { error: { status: "INTERNAL" } } });
  const d = await (await matrixRoute.POST(req("http://t/api/routes/matrix", { origins: O2, destination: DEST, provider: "google" }))).json();
  done();
  assert.equal(d.source, "osrm");
  assert.equal(d.trafficAware, false);
  assert.equal(d.fallbackReason, "http");
  assert.equal(d.results[1].durationSec, 900);
});
await test("/api/routes/matrix from the Python backend (x-internal-token) NEVER uses Google (its ETAs are spoken / sent to AI)", async () => {
  expect({ match: /osrm/, json: OSRM_TABLE });
  const d = await (await matrixRoute.POST(req("http://t/api/routes/matrix", { origins: O2, destination: DEST, provider: "google" }, { "x-internal-token": "internal-token" }))).json();
  done();
  assert.equal(d.source, "osrm");
});
await test("/api/routes/matrix without provider (local map) → OSRM only, no Google call", async () => {
  expect({ match: /osrm/, json: OSRM_TABLE });
  const d = await (await matrixRoute.POST(req("http://t/api/routes/matrix", { origins: O2, destination: DEST }))).json();
  done();
  assert.equal(d.source, "osrm");
});
await test("/api/routes/matrix outside India → no Google call", async () => {
  expect({ match: /osrm/, json: OSRM_TABLE });
  const d = await (await matrixRoute.POST(req("http://t/api/routes/matrix", { origins: O2, destination: { lat: 51.5, lng: -0.1 }, provider: "google" }))).json();
  done();
  assert.equal(d.fallbackReason, "outside_service_area");
});
await test("/api/routes/matrix rejects >25 origins and bad JSON", async () => {
  const many = Array.from({ length: 26 }, () => O2[0]);
  assert.equal((await matrixRoute.POST(req("http://t/api/routes/matrix", { origins: many, destination: DEST }))).status, 400);
  const bad = new Request("http://t/api/routes/matrix", { method: "POST", headers: { "x-real-ip": "10.8.0.1" }, body: "{not json" });
  assert.equal((await matrixRoute.POST(bad)).status, 400);
});
await test("/api/routes/single provider=google → polyline from Google + independent OSRM figures", async () => {
  expect(
    { match: /osrm\.test\/route/, json: { code: "Ok", routes: [{ distance: 4000, duration: 500, geometry: { coordinates: [[91.73, 26.14], [91.75, 26.18]] } }] } },
    { match: /computeRoutes/, json: { routes: [{ duration: "640s", distanceMeters: 4100, polyline: { encodedPolyline: "_p~iF~ps|U_ulLnnqC" } }] } },
  );
  const d = await (await singleRoute.POST(req("http://t/api/routes/single", { origin: O2[0], destination: DEST, provider: "google" }))).json();
  done();
  assert.equal(d.source, "google_routes");
  assert.equal(d.route.durationSec, 640);
  assert.deepEqual(d.independent, { distanceMeters: 4000, durationSec: 500 });
});
await test("per-user/IP limit on paid routing → silent OSRM fallback (emergency flow never blocked)", async () => {
  const ip = { "x-real-ip": "10.77.0.1" };
  for (let i = 0; i < 10; i++) {
    expect({ match: /osrm/, json: OSRM_TABLE }, { match: /computeRouteMatrix/, json: [{ originIndex: 0, destinationIndex: 0, duration: "60s", distanceMeters: 900, condition: "ROUTE_EXISTS" }] });
    await matrixRoute.POST(req("http://t/api/routes/matrix", { origins: O2, destination: DEST, provider: "google" }, ip));
  }
  expect({ match: /osrm/, json: OSRM_TABLE });
  const d = await (await matrixRoute.POST(req("http://t/api/routes/matrix", { origins: O2, destination: DEST, provider: "google" }, ip))).json();
  done();
  assert.equal(d.source, "osrm");
  assert.equal(d.fallbackReason, "rate_limited");
});
await test("/api/places/nearby validates input; unavailable → 200 with source 'unavailable'", async () => {
  assert.equal((await nearbyRoute.POST(req("http://t/api/places/nearby", { category: "casino", center: DEST }))).status, 400);
  assert.equal((await nearbyRoute.POST(req("http://t/api/places/nearby", { category: "hospital", center: { lat: 999, lng: 0 } }))).status, 400);
  env({ GOOGLE_PLACES_ENABLED: "off" });
  expect();
  const d = await (await nearbyRoute.POST(req("http://t/api/places/nearby", { category: "hospital", center: DEST }))).json();
  assert.equal(d.source, "unavailable");
  assert.equal(d.reason, "disabled");
  env({ GOOGLE_PLACES_ENABLED: undefined });
});
await test("/api/geocode/reverse POST: Google address for display, Nominatim label for persistence", async () => {
  expect(
    { match: /nominatim\.test\/reverse/, json: { address: { road: "GS Road", suburb: "Ganeshguri", city: "Guwahati", state_district: "Kamrup Metropolitan" } } },
    { match: /geocode\/json/, json: { status: "OK", results: [{ formatted_address: "GS Rd, Ganeshguri, Guwahati, Assam 781006, India", types: ["street_address"] }] } },
  );
  const d = await (await reverseRoute.POST(req("http://t/api/geocode/reverse", { lat: 26.15, lng: 91.78, display: "google" }))).json();
  done();
  assert.equal(d.label, "GS Road, Ganeshguri, Guwahati, Kamrup Metropolitan");
  assert.equal(d.displayLabel, "GS Rd, Ganeshguri, Guwahati, Assam");
  assert.equal(d.displaySource, "google");
});
await test("/api/geocode/reverse POST: Google down → display falls back to Nominatim; both down → coordinates (never invented)", async () => {
  env({ GOOGLE_GEOCODING_ENABLED: "false" });
  expect({ match: /nominatim/, json: { address: { suburb: "Dispur", city: "Guwahati" } } });
  let d = await (await reverseRoute.POST(req("http://t/api/geocode/reverse", { lat: 26.14, lng: 91.79, display: "google" }))).json();
  assert.equal(d.displayLabel, "Dispur, Guwahati");
  assert.equal(d.displaySource, "nominatim");
  expect({ match: /nominatim/, throw: new TypeError("fetch failed") });
  d = await (await reverseRoute.POST(req("http://t/api/geocode/reverse", { lat: 26.14, lng: 91.79, display: "google" }))).json();
  assert.equal(d.label, "26.14000, 91.79000");
  assert.equal(d.displaySource, "coordinates");
  env({ GOOGLE_GEOCODING_ENABLED: undefined });
});
await test("/api/maps/session: ticket counted against the map-load cap; cap reached → local fallback", async () => {
  env({ GOOGLE_CAP_MAPS_JS_DAY: "1" });
  let d = await (await sessionRoute.POST(req("http://t/api/maps/session", {}))).json();
  assert.equal(d.provider, "google");
  d = await (await sessionRoute.POST(req("http://t/api/maps/session", {}))).json();
  assert.equal(d.provider, "local");
  assert.equal(d.reason, "cap_day");
  env({ GOOGLE_CAP_MAPS_JS_DAY: undefined, GOOGLE_MAPS_JS_ENABLED: "false" });
  usage.__resetGoogleUsageForTests();
  d = await (await sessionRoute.POST(req("http://t/api/maps/session", {}))).json();
  assert.equal(d.provider, "local");
  assert.equal(d.reason, "disabled");
  env({ GOOGLE_MAPS_JS_ENABLED: undefined });
});
await test("no server key at all → every Google path refused, nothing fetched", async () => {
  env({ GOOGLE_MAPS_SERVER_KEY: undefined });
  expect();
  await assert.rejects(places.placeDetails("ChIJN1t_tDeuEmsRUsoyG83frY4"), (e) => e.reason === "disabled");
  assert.equal(calls.length, 0);
  env({ GOOGLE_MAPS_SERVER_KEY: SERVER_KEY });
});

rmSync(OUT, { recursive: true, force: true });
console.log(`\n${passed} passed, ${failures.length} failed`);
process.exit(failures.length ? 1 : 0);
