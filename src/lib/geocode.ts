import { googleFeature } from "@/store/mapProviderStore";

// Reverse geocoding through the app's own /api/geocode/reverse.
//
// Two labels exist on purpose (Google Maps Platform content restrictions):
//  * `label` — INDEPENDENT, from the stack's self-hosted Nominatim (OSM). The
//    only label that may be stored (incident records, Signals, volunteer
//    registry), put into SMS text, or sent to the voice/chat AI.
//  * `displayLabel` — what the UI shows next to the map. On the Google map it
//    is Google's address (Geocoding API), display-only; otherwise it equals
//    `label`.
// Neither ever invents a location: if every geocoder fails the caller keeps
// the raw coordinates.

/** Independent label only (unchanged contract — safe to persist / send to AI). */
export async function reverseGeocode(lat: number, lng: number): Promise<string> {
  const res = await fetch(`/api/geocode/reverse?lat=${encodeURIComponent(lat)}&lng=${encodeURIComponent(lng)}`, {
    cache: "no-store",
  });
  if (!res.ok) throw new Error("Geocode request failed");
  const data = (await res.json()) as { label?: string };
  return data.label || `${lat.toFixed(5)}, ${lng.toFixed(5)}`;
}

export interface GeocodeLabels {
  /** Independent (Nominatim) label — persist / AI-safe. */
  label: string;
  /** Display label — Google address on the Google map, else = label. */
  displayLabel: string;
  displaySource: "google" | "nominatim" | "coordinates";
}

/** Independent label + a display label (Google's address when on the Google map). */
export async function reverseGeocodeLabels(lat: number, lng: number): Promise<GeocodeLabels> {
  const coords = `${lat.toFixed(5)}, ${lng.toFixed(5)}`;
  try {
    const res = await fetch("/api/geocode/reverse", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lat, lng, display: googleFeature("geocoding") ? "google" : "independent" }),
      cache: "no-store",
    });
    if (!res.ok) throw new Error("geocode failed");
    const d = (await res.json()) as Partial<GeocodeLabels>;
    const label = d.label || coords;
    return {
      label,
      displayLabel: d.displayLabel || label,
      displaySource: d.displaySource ?? (d.label ? "nominatim" : "coordinates"),
    };
  } catch {
    return { label: coords, displayLabel: coords, displaySource: "coordinates" };
  }
}
