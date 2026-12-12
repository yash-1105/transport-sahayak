// Copies MapLibre's self-contained web-worker bundle to public/map/ so the
// browser loads it same-origin (src/components/map/maplibre.tsx →
// setWorkerUrl("/map/maplibre-gl-worker.mjs")). Run automatically on
// `npm install` (postinstall) and in deploy/web.Dockerfile.
import { copyFileSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const src = join(root, "node_modules/maplibre-gl/dist/maplibre-gl-worker.mjs");
const dst = join(root, "public/map/maplibre-gl-worker.mjs");
mkdirSync(dirname(dst), { recursive: true });
copyFileSync(src, dst);
console.log("copied maplibre worker ->", dst);
