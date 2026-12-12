import { create } from "zustand";

// Which map the user is looking at — Google Maps (default) or the self-hosted
// MapLibre fallback — and which server-side Google features are usable.
//
// Google content may only be shown on a Google map (Maps Platform terms), so
// everything Google-derived keys off this store: when the map falls back to
// MapLibre, routing switches to OSRM, Places discovery is hidden and
// geocoding labels come from Nominatim.
//
// Fallback triggers: no browser key / NEXT_PUBLIC_MAP_PROVIDER=local at build
// time; the server refusing a map-load ticket (switched off, cap reached);
// the Maps JS API reporting an auth / billing / load failure at runtime.

export type MapProvider = "google" | "local";
export interface GoogleFeatures {
  routes: boolean;
  places: boolean;
  details: boolean;
  geocoding: boolean;
}

const NO_FEATURES: GoogleFeatures = { routes: false, places: false, details: false, geocoding: false };
const FAIL_KEY = "ts_gmaps_failed";

function clientAllowsGoogle(): boolean {
  if (!process.env.NEXT_PUBLIC_GOOGLE_MAPS_BROWSER_KEY) return false;
  if ((process.env.NEXT_PUBLIC_MAP_PROVIDER ?? "google").toLowerCase() === "local") return false;
  try {
    if (typeof sessionStorage !== "undefined" && sessionStorage.getItem(FAIL_KEY)) return false;
  } catch {
    /* storage blocked — ignore */
  }
  return true;
}

interface MapProviderState {
  /** Provider of the main map; null until the first ticket is answered. */
  provider: MapProvider | null;
  /** Why the map is on the local fallback (null on Google). */
  reason: string | null;
  features: GoogleFeatures;
  trafficOn: boolean;
  setTraffic: (on: boolean) => void;
  /** Ask the server for a map-load ticket (one per Google map instance). */
  requestTicket: (primary: boolean) => Promise<MapProvider>;
  /** Runtime Google failure → switch every map to the local fallback. */
  googleFailed: (reason: string) => void;
}

export const useMapProviderStore = create<MapProviderState>((set, get) => ({
  provider: null,
  reason: null,
  features: NO_FEATURES,
  trafficOn: false,
  setTraffic: (on) => set({ trafficOn: on }),

  requestTicket: async (primary) => {
    const decide = (p: MapProvider, reason: string | null, features: GoogleFeatures) => {
      if (primary || get().provider === null) set({ provider: p, reason, features: p === "google" ? features : NO_FEATURES });
      return p;
    };
    if (!clientAllowsGoogle()) return decide("local", "not_configured", NO_FEATURES);
    // Secondary maps (volunteer picker, operator compare) follow the main map
    // once it is on the fallback — no point spending a ticket.
    if (!primary && get().provider === "local") return "local";
    try {
      const res = await fetch("/api/maps/session", { method: "POST", cache: "no-store" });
      const data = (await res.json()) as { provider?: MapProvider; reason?: string; features?: GoogleFeatures };
      const p: MapProvider = data.provider === "google" ? "google" : "local";
      return decide(p, p === "local" ? data.reason ?? "unavailable" : null, data.features ?? NO_FEATURES);
    } catch {
      return decide("local", "session_failed", NO_FEATURES);
    }
  },

  googleFailed: (reason) => {
    if (get().provider === "local" && get().reason === reason) return;
    try {
      sessionStorage.setItem(FAIL_KEY, reason);
    } catch {
      /* ignore */
    }
    console.warn(`[map] Google Maps unavailable (${reason}) — switching to the self-hosted map`);
    set({ provider: "local", reason, features: NO_FEATURES, trafficOn: false });
  },
}));

/** Routing provider to request from /api/routes/* for content shown on THIS map. */
export function routingProviderParam(): MapProvider {
  const s = useMapProviderStore.getState();
  return s.provider === "google" && s.features.routes ? "google" : "local";
}

/** True when Google content of the given kind may be fetched and displayed now. */
export function googleFeature(f: keyof GoogleFeatures): boolean {
  const s = useMapProviderStore.getState();
  return s.provider === "google" && s.features[f];
}

export function useGoogleFeature(f: keyof GoogleFeatures): boolean {
  return useMapProviderStore((s) => s.provider === "google" && s.features[f]);
}
