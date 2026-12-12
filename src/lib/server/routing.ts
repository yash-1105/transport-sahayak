// Routing-provider abstraction (self-hosted migration, 2026-12).
//
// Today's provider is a self-hosted OSRM (MLD, car profile) over the regional
// OpenStreetMap extract. It computes ROAD-NETWORK drive times from typical
// speed profiles — it has NO live-traffic input, so every caller labels these
// as "road-network estimate (no live traffic)", never as current traffic and
// never as an arrival time. A legitimate traffic-data source can be added
// later by implementing RoutingProvider (and setting trafficAware: true) —
// the /api/routes/* handlers and the UI stay unchanged.

export interface LatLng {
  lat: number;
  lng: number;
}
export interface MatrixResult {
  originIndex: number;
  distanceMeters: number;
  durationSec: number;
}
export interface SingleRoute {
  distanceMeters: number;
  durationSec: number;
  coords: [number, number][]; // [lat, lng]
}
export interface RoutingProvider {
  id: string; // reported to callers as `source`
  trafficAware: boolean;
  matrix(origins: LatLng[], destination: LatLng): Promise<MatrixResult[]>;
  route(origin: LatLng, destination: LatLng): Promise<SingleRoute | null>;
}

const fmt = (p: LatLng) => `${p.lng.toFixed(6)},${p.lat.toFixed(6)}`;

class OsrmProvider implements RoutingProvider {
  id = "osrm";
  trafficAware = false;
  constructor(private base: string) {}

  private async get(path: string): Promise<Record<string, unknown>> {
    const res = await fetch(`${this.base}${path}`, { cache: "no-store", signal: AbortSignal.timeout(8000) });
    const data = (await res.json()) as Record<string, unknown>;
    if (!res.ok && data?.code !== "NoRoute") throw new Error(`OSRM HTTP ${res.status}: ${String(data?.code ?? "")}`);
    return data;
  }

  async matrix(origins: LatLng[], destination: LatLng): Promise<MatrixResult[]> {
    const coords = [...origins, destination].map(fmt).join(";");
    const n = origins.length;
    const sources = Array.from({ length: n }, (_, i) => i).join(";");
    const data = await this.get(
      `/table/v1/driving/${coords}?sources=${sources}&destinations=${n}&annotations=duration,distance`,
    );
    if (data.code !== "Ok") return [];
    const durations = data.durations as (number | null)[][];
    const distances = data.distances as (number | null)[][];
    const out: MatrixResult[] = [];
    for (let i = 0; i < n; i++) {
      const d = durations?.[i]?.[0];
      const m = distances?.[i]?.[0];
      if (typeof d === "number" && typeof m === "number") {
        out.push({ originIndex: i, distanceMeters: Math.round(m), durationSec: Math.round(d) });
      }
    }
    return out;
  }

  async route(origin: LatLng, destination: LatLng): Promise<SingleRoute | null> {
    const data = await this.get(
      `/route/v1/driving/${fmt(origin)};${fmt(destination)}?overview=full&geometries=geojson&steps=false&alternatives=false`,
    );
    const r = (data.routes as { distance: number; duration: number; geometry: { coordinates: [number, number][] } }[] | undefined)?.[0];
    if (data.code !== "Ok" || !r) return null;
    return {
      distanceMeters: Math.round(r.distance),
      durationSec: Math.round(r.duration),
      coords: r.geometry.coordinates.map(([lng, lat]) => [lat, lng]),
    };
  }
}

export function getRoutingProvider(): RoutingProvider | null {
  const url = process.env.OSRM_URL?.trim();
  return url ? new OsrmProvider(url.replace(/\/+$/, "")) : null;
}

export function validLatLng(p: unknown): p is LatLng {
  const q = p as LatLng;
  return !!q && Number.isFinite(q.lat) && Number.isFinite(q.lng) && Math.abs(q.lat) <= 90 && Math.abs(q.lng) <= 180;
}
