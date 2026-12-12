// Provider-neutral map types shared by the Google Maps implementation
// (googlemap.tsx — the default) and the self-hosted MapLibre fallback
// (maplibre.tsx). App code imports from "@/components/map/mapkit", never from
// either implementation directly.

export type LatLngLiteral = { lat: number; lng: number };
export type MapKind = "google" | "local";

export interface MapListener {
  remove(): void;
}

/** The small imperative surface the app uses on the live map. Zoom numbers are
 *  always GOOGLE zoom levels (256-px tiles); the MapLibre facade translates. */
export interface MapApi {
  readonly kind: MapKind;
  getZoom(): number;
  setZoom(z: number): void;
  getCenter(): { lat(): number; lng(): number };
  setCenter(p: LatLngLiteral): void;
  panTo(p: LatLngLiteral): void;
  fitBounds(b: LatLngBounds, padding?: number): void;
  /** West, south, east, north — null before the first render. */
  getBoundsBox(): [number, number, number, number] | null;
  /** Animate to centre + (Google) zoom. */
  easeTo(center: LatLngLiteral, zoom: number): void;
  /** "idle" (camera settled) | "click" | other provider events. */
  addListener(event: string, fn: () => void): MapListener;
  addListenerOnce(event: string, fn: () => void): MapListener;
  setHeading(deg: number): void;
  setTilt(deg: number): void;
}

export class LatLngBounds {
  private minLat = Infinity;
  private minLng = Infinity;
  private maxLat = -Infinity;
  private maxLng = -Infinity;
  extend(p: LatLngLiteral): this {
    this.minLat = Math.min(this.minLat, p.lat);
    this.maxLat = Math.max(this.maxLat, p.lat);
    this.minLng = Math.min(this.minLng, p.lng);
    this.maxLng = Math.max(this.maxLng, p.lng);
    return this;
  }
  isEmpty(): boolean {
    return !Number.isFinite(this.minLat);
  }
  /** [[west, south], [east, north]] */
  toArray(): [[number, number], [number, number]] {
    return [
      [this.minLng, this.minLat],
      [this.maxLng, this.maxLat],
    ];
  }
  toLiteral(): { north: number; south: number; east: number; west: number } {
    return { north: this.maxLat, south: this.minLat, east: this.maxLng, west: this.minLng };
  }
}

export interface CircleOptions {
  map: MapApi;
  center: LatLngLiteral;
  radius: number; // metres
  strokeColor?: string;
  strokeOpacity?: number;
  strokeWeight?: number;
  fillColor?: string;
  fillOpacity?: number;
  clickable?: boolean;
  zIndex?: number;
}

/** Imperative circle (google.maps.Circle-like): setMap(null) removes it. */
export interface CircleHandle {
  addListener(event: "click", fn: () => void): MapListener;
  setMap(m: null): void;
}

export interface MapClickEvent {
  detail: { latLng: LatLngLiteral | null };
}
export interface MarkerDragEndEvent {
  latLng: { lat(): number; lng(): number } | null;
}

export interface MapProps {
  defaultCenter: LatLngLiteral;
  defaultZoom: number;
  className?: string;
  draggableCursor?: string;
  onClick?: (e: MapClickEvent) => void;
  children?: React.ReactNode;
  gestureHandling?: string;
  disableDefaultUI?: boolean;
  /** Ignored — the Google implementation always uses NEXT_PUBLIC_GOOGLE_MAPS_MAP_ID. */
  mapId?: string;
}

export interface AdvancedMarkerProps {
  position: LatLngLiteral;
  title?: string;
  zIndex?: number;
  draggable?: boolean;
  onClick?: () => void;
  onDragEnd?: (e: MarkerDragEndEvent) => void;
  children?: React.ReactNode;
}

export interface InfoWindowProps {
  position: LatLngLiteral;
  onClose?: () => void;
  shouldFocus?: boolean;
  children?: React.ReactNode;
}

export interface PolylineProps {
  path: LatLngLiteral[];
  strokeColor?: string;
  strokeWeight?: number;
  strokeOpacity?: number;
}
