// OpenStreetMap → Aggregator DPG responder-registry ingestion (replaces the
// Google Places sync, 2026-12 self-hosted migration).
//
// OSM is ONLY an ingestion source: deploy/osm/extract_pois.py extracts the
// corridor POIs offline from the locally downloaded regional extract into a
// JSON file; this module upserts them as responder_facility_1.0 items
// (Data Origin "openstreetmap", Capability Source "unverified"). The
// frontend never reads the file or OSM directly — it reads
// /api/aggregator/responders, which serves what the registry holds, exactly as
// it did for Google-synced items.
//
// Data © OpenStreetMap contributors, ODbL 1.0 (attribution shown in the UI).
// Runs on demand (deploy/ts.sh ingest-osm → POST /api/aggregator/sync) after
// the regional extract is refreshed; idempotent (upsert by Facility ID).

import { readFile } from "node:fs/promises";
import { CORRIDOR_POLYLINE } from "@/lib/corridorWaypoints";
import { distanceToCorridorKm } from "@/lib/corridorGeometry";
import type { GooglePlaceType } from "@/lib/types";
import {
  PLACE_TYPE_TO_FACILITY_TYPE,
  aggregatorEnabled,
  createResponderItem,
  fetchAllResponderItems,
  updateResponderItem,
} from "./client";

interface OsmPoi {
  osmId: string; // "node/123" | "way/456" | "relation/789"
  placeType: GooglePlaceType;
  name: string;
  lat: number;
  lng: number;
  address?: string;
  phone?: string | null;
}

export interface SyncSummary {
  ran: boolean;
  reason?: string;
  created: number;
  updated: number;
  unchanged: number;
  extractedAt?: string;
}

const POI_FILE = process.env.OSM_POI_FILE ?? "/data/osm-pois/pois.json";
let inFlight: Promise<SyncSummary> | null = null;

/** Runs a full OSM-extract → registry sync (deduped against in-flight runs). */
export function runOsmSync(): Promise<SyncSummary> {
  if (inFlight) return inFlight;
  inFlight = doSync().finally(() => {
    inFlight = null;
  });
  return inFlight;
}

async function doSync(): Promise<SyncSummary> {
  if (!aggregatorEnabled()) return { ran: false, reason: "no_aggregator_key", created: 0, updated: 0, unchanged: 0 };
  let file: { extractedAt?: string; records?: OsmPoi[] };
  try {
    file = JSON.parse(await readFile(/*turbopackIgnore: true*/ POI_FILE, "utf8"));
  } catch {
    return { ran: false, reason: "no_poi_file", created: 0, updated: 0, unchanged: 0 };
  }
  const records = Array.isArray(file.records) ? file.records : [];
  const extractedAt = file.extractedAt ?? new Date().toISOString();

  const existing = await fetchAllResponderItems();
  const byFacilityId = new Map(existing.map((it) => [String(it.item_state["Facility ID"] ?? ""), it]));

  let created = 0, updated = 0, unchanged = 0;
  for (const p of records) {
    const facilityType = PLACE_TYPE_TO_FACILITY_TYPE[p.placeType];
    if (!facilityType || !p.lat || !p.lng || !p.name) continue;
    const facilityId = `osm-${p.osmId.replace("/", "-")}`;
    const state: Record<string, unknown> = {
      "Facility ID": facilityId,
      "Facility Name": p.name,
      "Facility Type": facilityType,
      "Capability Source": "unverified",
      "Data Origin": "openstreetmap",
      "Place ID": `osm:${p.osmId}`,
      "Sample Data": false,
      "Attributes": {
        ...(p.address ? { address: p.address } : {}),
        ...(p.phone ? { phone: p.phone } : {}),
        distanceToCorridorKm: Math.round(distanceToCorridorKm({ lat: p.lat, lng: p.lng }, CORRIDOR_POLYLINE) * 10) / 10,
        attribution: "© OpenStreetMap contributors (ODbL)",
      },
      "Last Synced At": extractedAt,
    };
    const locations = [{ lat: p.lat, lng: p.lng, label: p.name }];
    const prior = byFacilityId.get(facilityId);
    if (!prior) {
      await createResponderItem(state, locations);
      created += 1;
    } else if (String(prior.item_state["Last Synced At"] ?? "") !== extractedAt) {
      await updateResponderItem(prior.item_id, state, locations);
      updated += 1;
    } else {
      unchanged += 1;
    }
  }
  return { ran: true, created, updated, unchanged, extractedAt };
}
