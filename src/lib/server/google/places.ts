// Google Places API (New) — on-demand, transient facility discovery.
//
// Compliance model (Google Maps Platform Terms + Places policies, read 2026-12):
//  * Results are fetched for the user's current request and returned to the
//    browser for display on the Google map. They are NEVER written to the
//    database, the Signals/Aggregator registry, logs, or any AI prompt.
//  * Only place IDs (explicitly exempt from caching restrictions) may be kept
//    by clients to fetch fresh details when the user interacts.
//  * Nearby/Text Search use Pro-tier field masks (no phone/hours/rating).
//    Phone numbers, opening hours and rating are Enterprise fields and are
//    fetched ONLY by Place Details, ONLY when a user selects one facility.
//  * Bounded radius / result counts; no pagination; no bulk or periodic sync.

import { googleCall } from "./client";
import { LIMITS } from "./config";
import type { LatLng } from "@/lib/server/routing";

const NEARBY_URL = "https://places.googleapis.com/v1/places:searchNearby";
const TEXT_URL = "https://places.googleapis.com/v1/places:searchText";
const DETAILS_URL = "https://places.googleapis.com/v1/places/";

// Pro SKU fields only.
const LIST_MASK = [
  "places.id",
  "places.displayName",
  "places.formattedAddress",
  "places.location",
  "places.primaryType",
  "places.businessStatus",
  "places.googleMapsUri",
].join(",");
// Text Search "IDs only" (Essentials, no charge) — used to resolve a registry
// facility to its Google place before an explicit details lookup.
const IDS_MASK = "places.id";
// Place Details: exactly the fields the details card displays. Contains
// Enterprise fields (phone / hours / rating) → billed as Place Details Enterprise.
const DETAILS_MASK = [
  "id",
  "displayName",
  "formattedAddress",
  "location",
  "nationalPhoneNumber",
  "internationalPhoneNumber",
  "regularOpeningHours.weekdayDescriptions",
  "currentOpeningHours.openNow",
  "businessStatus",
  "rating",
  "userRatingCount",
  "googleMapsUri",
].join(",");

/** Discovery categories. Emergency-responder categories only accept results
 *  whose Google type is that responder type; towing has no Google place type,
 *  so it uses Text Search plus a strict name filter. */
// primary: match on the place's PRIMARY type (includedPrimaryTypes) — with plain
// includedTypes, any clinic/doctor that merely lists "hospital" among its types
// qualifies (seen live: "Nerve specialist", sports-medicine clinics ahead of
// real hospitals). rank: hospitals by POPULARITY within the radius (a major
// hospital 3 km away beats a doctor's listing 200 m away; the UI then sorts
// the returned set by distance); everything else by DISTANCE.
export const PLACE_CATEGORIES = {
  hospital: { label: "Hospitals", types: ["hospital"], primary: true, rank: "POPULARITY", exclude: ["pharmacy", "drugstore", "dentist", "dental_clinic", "veterinary_care", "doctor", "physiotherapist", "medical_lab"] },
  police: { label: "Police stations", types: ["police"], primary: true, exclude: [] },
  fire_station: { label: "Fire stations", types: ["fire_station"], primary: true, exclude: [] },
  pharmacy: { label: "Pharmacies", types: ["pharmacy"], primary: true, exclude: [] },
  mechanic: { label: "Mechanics / car repair", types: ["car_repair"], exclude: [] },
  tyre: { label: "Tyre / puncture repair", types: ["tire_shop"], exclude: [] },
  fuel: { label: "Fuel stations", types: ["gas_station"], exclude: [] },
  towing: { label: "Towing / recovery", types: [] as string[], exclude: [], text: "vehicle towing service" },
} as const;
export type PlaceCategory = keyof typeof PLACE_CATEGORIES;
export const isPlaceCategory = (c: unknown): c is PlaceCategory =>
  typeof c === "string" && Object.prototype.hasOwnProperty.call(PLACE_CATEGORIES, c);

// Towing: a text query alone matches unrelated businesses, so a result is kept
// only if its NAME says it is a towing / recovery / crane service.
const TOWING_NAME = /\b(tow|towing|recovery|crane|hydra|breakdown)\b/i;
// Hospitals: individual doctors' listings, clinics, labs and diagnostic centres
// are not emergency hospitals even when Google types them "hospital".
const NOT_A_HOSPITAL = /^(dr\b|dr\.)|\b(clinic|specialist|diagnostics?|pathology|labs?|laboratory|dental|physiotherapy|chamber|consultation)\b/i;

export interface PlaceSummary {
  id: string;
  name: string;
  address: string | null;
  lat: number;
  lng: number;
  primaryType: string | null;
  businessStatus: string | null;
  googleMapsUri: string | null;
}

export interface PlaceDetails extends PlaceSummary {
  nationalPhoneNumber: string | null;
  internationalPhoneNumber: string | null;
  openNow: boolean | null;
  weekdayHours: string[] | null;
  rating: number | null;
  userRatingCount: number | null;
}

type RawPlace = {
  id?: string;
  displayName?: { text?: string };
  formattedAddress?: string;
  location?: { latitude?: number; longitude?: number };
  primaryType?: string;
  businessStatus?: string;
  googleMapsUri?: string;
  nationalPhoneNumber?: string;
  internationalPhoneNumber?: string;
  regularOpeningHours?: { weekdayDescriptions?: string[] };
  currentOpeningHours?: { openNow?: boolean };
  rating?: number;
  userRatingCount?: number;
};

const PLACE_ID = /^[A-Za-z0-9_-]{10,300}$/;
export const validPlaceId = (id: unknown): id is string => typeof id === "string" && PLACE_ID.test(id);

function summary(p: RawPlace): PlaceSummary | null {
  const lat = p.location?.latitude;
  const lng = p.location?.longitude;
  if (!validPlaceId(p.id) || typeof lat !== "number" || typeof lng !== "number") return null;
  return {
    id: p.id,
    name: p.displayName?.text?.trim() || "Unnamed place",
    address: p.formattedAddress ?? null,
    lat,
    lng,
    primaryType: p.primaryType ?? null,
    businessStatus: p.businessStatus ?? null,
    googleMapsUri: p.googleMapsUri ?? null,
  };
}

export function filterCategory(cat: PlaceCategory, places: PlaceSummary[]): PlaceSummary[] {
  const def = PLACE_CATEGORIES[cat];
  return places.filter((p) => {
    if (p.businessStatus === "CLOSED_PERMANENTLY") return false;
    if (cat === "towing") return TOWING_NAME.test(p.name);
    if (cat === "hospital" && NOT_A_HOSPITAL.test(p.name)) return false;
    return !(def.exclude as readonly string[]).includes(p.primaryType ?? "");
  });
}

export async function nearbySearch(cat: PlaceCategory, center: LatLng, radiusM: number, max: number): Promise<PlaceSummary[]> {
  const def = PLACE_CATEGORIES[cat];
  const radius = Math.min(Math.max(500, Math.round(radiusM)), LIMITS.nearbyMaxRadiusM);
  const count = Math.min(Math.max(1, Math.round(max)), LIMITS.nearbyMaxResults);
  const circle = { center: { latitude: center.lat, longitude: center.lng }, radius };
  let raw: { places?: RawPlace[] };
  if ("text" in def) {
    raw = await googleCall({
      api: "places_text",
      url: TEXT_URL,
      fieldMask: LIST_MASK,
      body: { textQuery: def.text, pageSize: count, locationBias: { circle }, languageCode: "en", regionCode: "IN" },
    });
  } else {
    raw = await googleCall({
      api: "places_nearby",
      url: NEARBY_URL,
      fieldMask: LIST_MASK,
      body: {
        ...("primary" in def && def.primary ? { includedPrimaryTypes: def.types } : { includedTypes: def.types }),
        maxResultCount: count,
        rankPreference: "rank" in def ? def.rank : "DISTANCE",
        locationRestriction: { circle },
        languageCode: "en",
        regionCode: "IN",
      },
    });
  }
  const list = (raw.places ?? []).map(summary).filter((p): p is PlaceSummary => !!p);
  return filterCategory(cat, list);
}

/** Landmark / place search for picking an incident location. */
export async function textSearch(query: string, bias: LatLng): Promise<PlaceSummary[]> {
  const raw = await googleCall<{ places?: RawPlace[] }>({
    api: "places_text",
    url: TEXT_URL,
    fieldMask: LIST_MASK,
    body: {
      textQuery: query.slice(0, LIMITS.textQueryMaxLen),
      pageSize: LIMITS.textMaxResults,
      locationBias: { circle: { center: { latitude: bias.lat, longitude: bias.lng }, radius: 30_000 } },
      languageCode: "en",
      regionCode: "IN",
    },
  });
  return (raw.places ?? []).map(summary).filter((p): p is PlaceSummary => !!p);
}

/** Resolve a named facility near a point to a place ID (IDs-only SKU, $0). */
export async function findPlaceId(name: string, near: LatLng): Promise<string | null> {
  const raw = await googleCall<{ places?: { id?: string }[] }>({
    api: "places_text_ids",
    url: TEXT_URL,
    fieldMask: IDS_MASK,
    body: {
      textQuery: name.slice(0, LIMITS.textQueryMaxLen),
      pageSize: 1,
      locationBias: { circle: { center: { latitude: near.lat, longitude: near.lng }, radius: 500 } },
      languageCode: "en",
      regionCode: "IN",
    },
  });
  const id = raw.places?.[0]?.id;
  return validPlaceId(id) ? id : null;
}

export async function placeDetails(placeId: string): Promise<PlaceDetails | null> {
  if (!validPlaceId(placeId)) return null;
  const p = await googleCall<RawPlace>({
    api: "places_details",
    url: `${DETAILS_URL}${encodeURIComponent(placeId)}?languageCode=en&regionCode=IN`,
    method: "GET",
    fieldMask: DETAILS_MASK,
  });
  const s = summary(p);
  if (!s) return null;
  return {
    ...s,
    nationalPhoneNumber: p.nationalPhoneNumber ?? null,
    internationalPhoneNumber: p.internationalPhoneNumber ?? null,
    openNow: typeof p.currentOpeningHours?.openNow === "boolean" ? p.currentOpeningHours.openNow : null,
    weekdayHours: p.regularOpeningHours?.weekdayDescriptions ?? null,
    rating: typeof p.rating === "number" ? p.rating : null,
    userRatingCount: typeof p.userRatingCount === "number" ? p.userRatingCount : null,
  };
}
