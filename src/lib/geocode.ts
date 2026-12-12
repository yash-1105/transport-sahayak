// Reverse geocoding via the app's own /api/geocode/reverse, which queries the
// SELF-HOSTED Nominatim (regional OpenStreetMap extract) server-side — the
// browser never calls the public nominatim.openstreetmap.org service.
// Same return contract as before: a short human-readable label.
export async function reverseGeocode(lat: number, lng: number): Promise<string> {
  const res = await fetch(`/api/geocode/reverse?lat=${encodeURIComponent(lat)}&lng=${encodeURIComponent(lng)}`, {
    cache: "no-store",
  });
  if (!res.ok) throw new Error("Geocode request failed");
  const data = (await res.json()) as { label?: string };
  return data.label || `${lat.toFixed(5)}, ${lng.toFixed(5)}`;
}
