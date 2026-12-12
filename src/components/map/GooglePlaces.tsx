"use client";

// Google Places (New) discovery — UI side.
//
//  * Searches run ONLY on an explicit action (choosing a category / pressing
//    "Search this area") — never while panning or zooming. Bounded radius
//    (≤ 10 km) and ≤ 10 results; an identical repeat search (same category,
//    radius, centre within 250 m) reuses the results on screen.
//  * Results are transient: held in memory while shown on the GOOGLE map,
//    cleared when the map falls back to the self-hosted map, never stored,
//    never sent to the Signals/Aggregator registry or any AI model.
//  * Phone / hours / rating are Place Details (Enterprise) fields: fetched only
//    when the user opens ONE facility. A missing phone number is shown as
//    "not listed" — never generated or guessed. Calling is always the user's
//    own tap on a tel: link; nothing dials automatically.
//  * Business listings are not verified emergency-response availability, and
//    the UI says so.

import React, { useEffect, useState } from "react";
import { create } from "zustand";
import { C, RADIUS } from "@/lib/design";
import { useMapProviderStore } from "@/store/mapProviderStore";

export type PlaceCategory = "hospital" | "police" | "fire_station" | "pharmacy" | "mechanic" | "towing" | "tyre" | "fuel";

export const PLACE_CATEGORY_UI: { key: PlaceCategory; en: string; hi: string; color: string }[] = [
  { key: "hospital", en: "Hospitals", hi: "अस्पताल", color: "#2456A6" },
  { key: "police", en: "Police", hi: "पुलिस", color: "#4F46E5" },
  { key: "fire_station", en: "Fire stations", hi: "दमकल", color: "#C6362C" },
  { key: "pharmacy", en: "Pharmacies", hi: "दवा दुकानें", color: "#0D9488" },
  { key: "mechanic", en: "Mechanics", hi: "मैकेनिक", color: "#374151" },
  { key: "towing", en: "Towing", hi: "टोइंग", color: "#6B7280" },
  { key: "tyre", en: "Tyre / puncture", hi: "टायर", color: "#57534E" },
  { key: "fuel", en: "Fuel", hi: "पेट्रोल पंप", color: "#B45309" },
];
export const categoryColor = (c: PlaceCategory | null) => PLACE_CATEGORY_UI.find((x) => x.key === c)?.color ?? C.blue;

export interface GPlace {
  id: string;
  name: string;
  address: string | null;
  lat: number;
  lng: number;
  primaryType: string | null;
  businessStatus: string | null;
  googleMapsUri: string | null;
}
export interface GPlaceDetails extends GPlace {
  nationalPhoneNumber: string | null;
  internationalPhoneNumber: string | null;
  openNow: boolean | null;
  weekdayHours: string[] | null;
  rating: number | null;
  userRatingCount: number | null;
}

type Status = "idle" | "loading" | "done" | "unavailable" | "error";

function metres(a: { lat: number; lng: number }, b: { lat: number; lng: number }) {
  const R = 6_371_000;
  const dLat = ((b.lat - a.lat) * Math.PI) / 180;
  const dLng = ((b.lng - a.lng) * Math.PI) / 180;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos((a.lat * Math.PI) / 180) * Math.cos((b.lat * Math.PI) / 180) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
}
export const distanceKm = (a: { lat: number; lng: number }, b: { lat: number; lng: number }) => metres(a, b) / 1000;

interface PlacesState {
  category: PlaceCategory | null;
  radiusKm: number;
  /** Radius of the search whose results are on screen. */
  searchedRadiusKm: number | null;
  center: { lat: number; lng: number } | null;
  places: GPlace[];
  status: Status;
  message: string | null;
  setRadius: (km: number) => void;
  search: (category: PlaceCategory, center: { lat: number; lng: number }) => Promise<void>;
  clear: () => void;
}

export const useGooglePlacesStore = create<PlacesState>((set, get) => ({
  category: null,
  radiusKm: 5,
  searchedRadiusKm: null,
  center: null,
  places: [],
  status: "idle",
  message: null,
  setRadius: (km) => set({ radiusKm: km }),
  clear: () => set({ category: null, center: null, searchedRadiusKm: null, places: [], status: "idle", message: null }),
  search: async (category, center) => {
    const s = get();
    if (s.status === "loading") return;
    // Same category + radius + (almost) same centre → keep what is on screen.
    if (s.status === "done" && s.category === category && s.searchedRadiusKm === s.radiusKm && s.center && metres(s.center, center) < 250) return;
    set({ category, center, searchedRadiusKm: s.radiusKm, status: "loading", message: null, places: [] });
    try {
      const res = await fetch("/api/places/nearby", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ category, center, radiusM: get().radiusKm * 1000, maxResults: 10 }),
        cache: "no-store",
      });
      const data = await res.json().catch(() => ({}));
      if (data.source === "google" && Array.isArray(data.places)) {
        const places = (data.places as GPlace[]).sort((a, b) => metres(center, a) - metres(center, b));
        set({ places, status: "done", message: places.length ? null : "No matching places found within this radius." });
      } else {
        set({
          status: "unavailable",
          message:
            data.reason === "rate_limited"
              ? "Too many searches — please wait a few minutes."
              : "Google Places search is unavailable right now. The facility layers above still work.",
        });
      }
    } catch {
      set({ status: "error", message: "Search failed — check your connection." });
    }
  },
}));

// Clear Google results the moment the map leaves Google (fallback).
useMapProviderStore.subscribe((s, prev) => {
  if (prev.provider === "google" && s.provider !== "google") useGooglePlacesStore.getState().clear();
});

// ── Details (on demand, short-lived in-page memory only) ─────────────────────
const DETAILS_TTL_MS = 5 * 60_000;
const detailsMem = new Map<string, { at: number; p: Promise<GPlaceDetails | null> }>();

export function fetchPlaceDetails(placeId: string): Promise<GPlaceDetails | null> {
  const hit = detailsMem.get(placeId);
  if (hit && Date.now() - hit.at < DETAILS_TTL_MS) return hit.p;
  const p = fetch("/api/places/details", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ placeId }),
    cache: "no-store",
  })
    .then((r) => r.json())
    .then((d) => (d.source === "google" && d.place ? (d.place as GPlaceDetails) : null))
    .catch(() => null);
  detailsMem.set(placeId, { at: Date.now(), p });
  p.then((v) => {
    if (!v) detailsMem.delete(placeId); // do not remember failures
  });
  return p;
}

// ── Pieces ───────────────────────────────────────────────────────────────────
function Attribution({ small }: { small?: boolean }) {
  return (
    <span style={{ fontSize: small ? 10 : 10.5, color: C.muted }}>
      Results from <span style={{ fontWeight: 600, color: C.secondary }}>Google Maps</span>
    </span>
  );
}

const DISCLAIMER = "Business listing from Google Maps — not a verified emergency-response availability or dispatch.";

function statusText(s: string | null): string | null {
  if (s === "CLOSED_TEMPORARILY") return "Temporarily closed (per Google)";
  if (s === "CLOSED_PERMANENTLY") return "Permanently closed (per Google)";
  return null;
}

/** Facility card shown in the map popup for a Google result. Fetches Place
 *  Details on mount (the user selected this facility). */
export function GooglePlaceCard({ place, categoryLabel }: { place: GPlace; categoryLabel?: string }) {
  const [details, setDetails] = useState<GPlaceDetails | null>(null);
  const [state, setState] = useState<"loading" | "done" | "failed">("loading");
  const [showHours, setShowHours] = useState(false);
  useEffect(() => {
    let alive = true;
    fetchPlaceDetails(place.id).then((d) => {
      if (!alive) return;
      setDetails(d);
      setState(d ? "done" : "failed");
    });
    return () => {
      alive = false;
    };
  }, [place.id]);
  return <PlaceDetailsView base={place} details={details} state={state} categoryLabel={categoryLabel} showHours={showHours} onToggleHours={() => setShowHours((v) => !v)} />;
}

function PlaceDetailsView({
  base,
  details,
  state,
  categoryLabel,
  showHours,
  onToggleHours,
}: {
  base: GPlace;
  details: GPlaceDetails | null;
  state: "loading" | "done" | "failed";
  categoryLabel?: string;
  showHours: boolean;
  onToggleHours: () => void;
}) {
  const p = details ?? base;
  const status = statusText(p.businessStatus);
  const phone = details?.nationalPhoneNumber ?? details?.internationalPhoneNumber ?? null;
  const tel = (details?.internationalPhoneNumber ?? details?.nationalPhoneNumber ?? "").replace(/[^\d+]/g, "");
  return (
    <div className="text-xs leading-relaxed" style={{ minWidth: 210, maxWidth: 270, color: C.body }}>
      {categoryLabel && <p style={{ fontSize: 10, fontWeight: 700, letterSpacing: ".06em", textTransform: "uppercase", color: C.muted }}>{categoryLabel}</p>}
      <p style={{ fontSize: 13, fontWeight: 600, color: C.ink }}>{p.name}</p>
      {p.address && <p style={{ color: C.secondary, marginTop: 1 }}>{p.address}</p>}
      {status && <p style={{ color: C.red, fontWeight: 600, marginTop: 3 }}>{status}</p>}

      <div style={{ marginTop: 6, paddingTop: 6, borderTop: `1px solid ${C.hairline}` }}>
        {state === "loading" && <p style={{ color: C.muted }}>Loading contact details…</p>}
        {state === "failed" && <p style={{ color: C.muted }}>Contact details unavailable right now.</p>}
        {state === "done" && details && (
          <>
            {phone ? (
              <a
                href={`tel:${tel}`}
                className="inline-flex items-center"
                style={{ gap: 6, background: C.blue, color: "#fff", borderRadius: RADIUS.pill, padding: "5px 12px", fontWeight: 600, fontSize: 12, textDecoration: "none" }}
              >
                <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                  <path d="M6.6 10.8a15.1 15.1 0 0 0 6.6 6.6l2.2-2.2a1 1 0 0 1 1-.25 11.4 11.4 0 0 0 3.6.57 1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1c0 1.25.2 2.45.57 3.57a1 1 0 0 1-.25 1z" />
                </svg>
                Call {phone}
              </a>
            ) : (
              <p style={{ color: C.secondary }}>Phone number: not listed on Google</p>
            )}
            {details.openNow !== null && (
              <p style={{ marginTop: 5, color: details.openNow ? "#15803d" : C.red, fontWeight: 600 }}>
                {details.openNow ? "Open now" : "Closed now"} <span style={{ color: C.muted, fontWeight: 400 }}>(listed hours)</span>
              </p>
            )}
            {details.weekdayHours && details.weekdayHours.length > 0 && (
              <>
                <button onClick={onToggleHours} style={{ marginTop: 3, fontSize: 11, color: C.blue, background: "none", border: "none", padding: 0, cursor: "pointer" }}>
                  {showHours ? "Hide hours" : "Show listed hours"}
                </button>
                {showHours && (
                  <ul style={{ marginTop: 2, color: C.secondary, fontSize: 11 }}>
                    {details.weekdayHours.map((h) => (
                      <li key={h}>{h}</li>
                    ))}
                  </ul>
                )}
              </>
            )}
            {details.rating !== null && (
              <p style={{ marginTop: 3, color: C.secondary }}>
                Google rating {details.rating.toFixed(1)}
                {details.userRatingCount ? ` (${details.userRatingCount})` : ""}
              </p>
            )}
          </>
        )}
        {p.googleMapsUri && (
          <a href={p.googleMapsUri} target="_blank" rel="noopener noreferrer" style={{ display: "inline-block", marginTop: 5, color: C.blue, fontSize: 11.5 }}>
            Open in Google Maps ↗
          </a>
        )}
      </div>
      <p style={{ marginTop: 6, fontSize: 10, color: C.faint }}>{DISCLAIMER}</p>
      <div style={{ marginTop: 2 }}>
        <Attribution small />
      </div>
    </div>
  );
}

/** "Find phone on Google" for a facility from the independent registry
 *  (curated / OpenStreetMap). Explicit tap only; display-only result. */
export function GoogleContactLookup({ name, lat, lng }: { name: string; lat: number; lng: number }) {
  const enabled = useMapProviderStore((s) => s.provider === "google" && s.features.details);
  const [state, setState] = useState<"idle" | "loading" | "done" | "none" | "failed">("idle");
  const [details, setDetails] = useState<GPlaceDetails | null>(null);
  const [showHours, setShowHours] = useState(false);
  if (!enabled) return null;
  const run = async () => {
    setState("loading");
    try {
      const res = await fetch("/api/places/match", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, lat, lng }),
        cache: "no-store",
      });
      const d = await res.json();
      if (d.source === "google" && d.place) {
        setDetails(d.place as GPlaceDetails);
        setState("done");
      } else setState(d.reason === "no_match" ? "none" : "failed");
    } catch {
      setState("failed");
    }
  };
  if (state === "idle")
    return (
      <button
        onClick={run}
        style={{ marginTop: 6, fontSize: 11.5, fontWeight: 600, color: C.blue, background: "#fff", border: `1px solid ${C.border}`, borderRadius: RADIUS.pill, padding: "4px 10px", cursor: "pointer" }}
      >
        Find phone & hours on Google
      </button>
    );
  if (state === "loading") return <p style={{ marginTop: 6, fontSize: 11.5, color: C.muted }}>Looking up Google listing…</p>;
  if (state === "none") return <p style={{ marginTop: 6, fontSize: 11.5, color: C.muted }}>No matching Google listing near this facility.</p>;
  if (state === "failed" || !details) return <p style={{ marginTop: 6, fontSize: 11.5, color: C.muted }}>Google lookup unavailable right now.</p>;
  return (
    <div style={{ marginTop: 8, paddingTop: 6, borderTop: `1px dashed ${C.border}` }}>
      <p style={{ fontSize: 10, fontWeight: 700, letterSpacing: ".06em", color: C.muted }}>GOOGLE LISTING</p>
      <PlaceDetailsView base={details} details={details} state="done" showHours={showHours} onToggleHours={() => setShowHours((v) => !v)} />
    </div>
  );
}

/** Marker pin for a Google search result: category colour, white magnifier. */
export function GooglePlacePin({ color }: { color: string }) {
  return (
    <div
      style={{
        width: 26,
        height: 26,
        borderRadius: "50% 50% 50% 4px",
        transform: "rotate(-45deg)",
        background: color,
        border: "2px solid #fff",
        boxShadow: "0 2px 6px rgba(28,36,52,.35)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
      }}
    >
      <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#fff" strokeWidth="3" style={{ transform: "rotate(45deg)" }} aria-hidden="true">
        <circle cx="10" cy="10" r="6" />
        <path d="M15 15l5 5" />
      </svg>
    </div>
  );
}

/** Floating-panel section: category chips, radius, results list. */
export function GoogleDiscoverySection({
  center,
  centerLabel,
  showHindi,
  onSelect,
}: {
  center: { lat: number; lng: number };
  centerLabel: string;
  showHindi: boolean;
  onSelect: (p: GPlace) => void;
}) {
  const enabled = useMapProviderStore((s) => s.provider === "google" && s.features.places);
  const { category, radiusKm, searchedRadiusKm, places, status, message, search, setRadius, clear, center: searchedAt } = useGooglePlacesStore();
  if (!enabled) return null;
  const stale = !!category && !!searchedAt && (metres(searchedAt, center) >= 250 || searchedRadiusKm !== radiusKm);
  const chip = (on: boolean, color: string): React.CSSProperties => ({
    padding: "5px 10px",
    border: `1px solid ${on ? color : C.border}`,
    borderRadius: RADIUS.pill,
    background: on ? `${color}18` : "#fff",
    color: on ? color : C.secondary,
    fontSize: 11.5,
    fontWeight: 600,
    cursor: status === "loading" ? "wait" : "pointer",
  });
  return (
    <div style={{ padding: "2px 10px 4px" }}>
      <div className="flex items-baseline justify-between" style={{ padding: "6px 0 4px" }}>
        <span style={{ fontSize: 10.5, fontWeight: 600, letterSpacing: ".09em", textTransform: "uppercase", color: C.muted }}>
          Search nearby{showHindi && <span style={{ fontWeight: 500 }}> · आस-पास खोजें</span>}
        </span>
        <Attribution small />
      </div>
      <p style={{ fontSize: 11, color: C.muted, marginBottom: 6 }}>Near {centerLabel}</p>
      <div className="flex flex-wrap" style={{ gap: 5 }}>
        {PLACE_CATEGORY_UI.map((c) => (
          <button key={c.key} disabled={status === "loading"} onClick={() => search(c.key, center)} style={chip(category === c.key, c.color)}>
            {c.en}
          </button>
        ))}
      </div>
      <div className="flex items-center" style={{ gap: 6, marginTop: 7, fontSize: 11, color: C.secondary }}>
        <span>Radius</span>
        {[2, 5, 10].map((km) => (
          <button
            key={km}
            onClick={() => setRadius(km)}
            style={{ ...chip(radiusKm === km, C.blue), padding: "2px 8px", fontSize: 11 }}
          >
            {km} km
          </button>
        ))}
        {stale && category && status !== "loading" && (
          <button
            onClick={() => search(category, center)}
            style={{ marginLeft: "auto", fontSize: 11, color: C.blue, background: "none", border: "none", cursor: "pointer", fontWeight: 600 }}
            title="Search again around the current map centre / incident"
          >
            Search this area
          </button>
        )}
      </div>
      {status === "loading" && <p style={{ fontSize: 11.5, color: C.muted, marginTop: 8 }}>Searching Google Maps…</p>}
      {message && <p style={{ fontSize: 11.5, color: status === "done" ? C.muted : C.red, marginTop: 8 }}>{message}</p>}
      {places.length > 0 && (
        <div style={{ marginTop: 6 }}>
          {places.map((p) => (
            <div key={p.id} onClick={() => onSelect(p)} className="ts-row flex items-center gap-2.5 cursor-pointer" style={{ padding: "7px 4px", borderRadius: 9 }}>
              <span style={{ width: 9, height: 9, borderRadius: "50%", background: categoryColor(category), flex: "none" }} />
              <span className="flex-1 min-w-0" style={{ lineHeight: 1.25 }}>
                <span style={{ display: "block", fontSize: 12.5, fontWeight: 500, color: C.ink, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{p.name}</span>
                {p.address && <span style={{ display: "block", fontSize: 11, color: C.muted, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{p.address}</span>}
              </span>
              <span style={{ fontSize: 11.5, fontWeight: 600, color: C.blue, flex: "none" }}>
                {searchedAt ? `${distanceKm(searchedAt, p).toFixed(1)} km` : ""}
              </span>
            </div>
          ))}
          <div className="flex items-center justify-between" style={{ marginTop: 4 }}>
            <span style={{ fontSize: 10, color: C.faint }}>Straight-line distance · listings not verified</span>
            <button onClick={clear} style={{ fontSize: 11, color: C.secondary, background: "none", border: "none", cursor: "pointer" }}>
              Clear
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
