"use client";

// MapLibre GL JS map layer (self-hosted migration, 2026-12 — replaces
// @vis.gl/react-google-maps + the Google Maps JavaScript API).
//
// Exposes the SAME small component/hook surface the app used from @vis.gl
// (MapProvider≈APIProvider, Map, AdvancedMarker, InfoWindow, Polyline, useMap)
// plus Circle / LatLngBounds stand-ins for google.maps.Circle /
// google.maps.LatLngBounds, so the map components kept their layout,
// markers, popups and behaviour with minimal edits.
//
//  * Basemap: self-hosted OpenMapTiles-schema vector tiles (PMTiles archive of
//    the regional OSM extract) + OSM Bright style, sprites and glyphs, all
//    served by the stack's own nginx under /map/ — no third-party tile CDN.
//  * Zoom levels: callers keep using GOOGLE zoom numbers (256-px tiles). The
//    MapLibre engine uses 512-px tiles, i.e. engine zoom = Google zoom − 1;
//    the translation happens here so existing thresholds keep their meaning.
//  * Attribution (© OpenMapTiles © OpenStreetMap contributors) is always shown
//    — required by the data licences, even where the UI hides other controls.

import React, {
  createContext,
  forwardRef,
  useContext,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import "maplibre-gl/dist/maplibre-gl.css";
import type * as ML from "maplibre-gl";

type MLModule = typeof ML;
export type LatLngLiteral = { lat: number; lng: number };

const ZOOM_OFFSET = 1; // Google zoom = engine zoom + 1
const STYLE_URL = process.env.NEXT_PUBLIC_MAP_STYLE_URL ?? "/map/style.json";
const WORKER_URL = process.env.NEXT_PUBLIC_MAP_WORKER_URL ?? "/map/maplibre-gl-worker.mjs";

// ── Library + style loading (browser only, once) ─────────────────────────────
let mlib: MLModule | null = null;
let libPromise: Promise<MLModule> | null = null;
function loadLib(): Promise<MLModule> {
  if (mlib) return Promise.resolve(mlib);
  libPromise ??= (async () => {
    const lib = (await import("maplibre-gl")) as unknown as MLModule;
    const { Protocol } = await import("pmtiles");
    lib.setWorkerUrl(new URL(WORKER_URL, window.location.origin).href);
    const protocol = new Protocol();
    lib.addProtocol("pmtiles", protocol.tile);
    mlib = lib;
    return lib;
  })();
  return libPromise;
}

let stylePromise: Promise<ML.StyleSpecification> | null = null;
function loadStyle(): Promise<ML.StyleSpecification> {
  stylePromise ??= fetch(STYLE_URL)
    .then((r) => {
      if (!r.ok) throw new Error(`map style HTTP ${r.status}`);
      return r.text();
    })
    .then((txt) => JSON.parse(txt.split("{origin}").join(window.location.origin)) as ML.StyleSpecification)
    .catch((e) => {
      stylePromise = null;
      throw e;
    });
  return stylePromise;
}

// ── Map facade (the google.maps.Map methods the app calls) ───────────────────
export interface MapListener {
  remove(): void;
}

export class MapApi {
  constructor(public readonly raw: ML.Map) {}
  getZoom(): number {
    return this.raw.getZoom() + ZOOM_OFFSET;
  }
  setZoom(z: number): void {
    this.raw.easeTo({ zoom: z - ZOOM_OFFSET, duration: 250 });
  }
  getCenter(): { lat(): number; lng(): number } {
    const c = this.raw.getCenter();
    return { lat: () => c.lat, lng: () => c.lng };
  }
  setCenter(p: LatLngLiteral): void {
    this.raw.jumpTo({ center: [p.lng, p.lat] });
  }
  panTo(p: LatLngLiteral): void {
    this.raw.easeTo({ center: [p.lng, p.lat], duration: 400 });
  }
  fitBounds(b: LatLngBounds, padding = 0): void {
    if (b.isEmpty()) return;
    this.raw.fitBounds(b.toArray(), { padding, duration: 0 });
  }
  /** "idle" | "click" | any MapLibre map event. */
  addListener(event: string, fn: () => void): MapListener {
    this.raw.on(event as keyof ML.MapEventType, fn);
    return { remove: () => this.raw.off(event as keyof ML.MapEventType, fn) };
  }
  addListenerOnce(event: string, fn: () => void): MapListener {
    this.raw.once(event as keyof ML.MapEventType, fn);
    return { remove: () => this.raw.off(event as keyof ML.MapEventType, fn) };
  }
  setHeading(deg: number): void {
    this.raw.easeTo({ bearing: deg, duration: 300 });
  }
  setTilt(deg: number): void {
    this.raw.easeTo({ pitch: deg, duration: 300 });
  }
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
  toArray(): [[number, number], [number, number]] {
    return [
      [this.minLng, this.minLat],
      [this.maxLng, this.maxLat],
    ];
  }
}

// Run fn once the style is loaded (sources/layers can only be added then).
function whenStyleReady(map: ML.Map, fn: () => void): () => void {
  if (map.isStyleLoaded()) {
    fn();
    return () => {};
  }
  let done = false;
  const h = () => {
    if (done || !map.isStyleLoaded()) return;
    done = true;
    map.off("styledata", h);
    fn();
  };
  map.on("styledata", h);
  return () => {
    done = true;
    map.off("styledata", h);
  };
}

let seq = 0;
const nextId = (p: string) => `ts-${p}-${++seq}`;

// ── Circle (stand-in for google.maps.Circle) ─────────────────────────────────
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

function circlePolygon(c: LatLngLiteral, radiusM: number, steps = 64): GeoJSON.Feature<GeoJSON.Polygon> {
  const coords: [number, number][] = [];
  const dLat = radiusM / 111_320;
  const dLng = radiusM / (111_320 * Math.cos((c.lat * Math.PI) / 180));
  for (let i = 0; i <= steps; i++) {
    const a = (i / steps) * 2 * Math.PI;
    coords.push([c.lng + dLng * Math.cos(a), c.lat + dLat * Math.sin(a)]);
  }
  return { type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: [coords] } };
}

export class Circle {
  private id = nextId("circle");
  private map: ML.Map | null;
  private cancelReady: () => void;
  private clickFns: Array<() => void> = [];
  private onClick = () => this.clickFns.forEach((f) => f());
  private onEnter = () => {
    if (this.map) this.map.getCanvas().style.cursor = "pointer";
  };
  private onLeave = () => {
    if (this.map) this.map.getCanvas().style.cursor = "";
  };

  constructor(private o: CircleOptions) {
    this.map = o.map.raw;
    const map = this.map;
    this.cancelReady = whenStyleReady(map, () => {
      if (this.map !== map) return;
      map.addSource(this.id, { type: "geojson", data: circlePolygon(o.center, o.radius) });
      map.addLayer({
        id: `${this.id}-fill`,
        type: "fill",
        source: this.id,
        paint: { "fill-color": o.fillColor ?? "#000", "fill-opacity": o.fillOpacity ?? 0.2 },
      });
      map.addLayer({
        id: `${this.id}-line`,
        type: "line",
        source: this.id,
        paint: {
          "line-color": o.strokeColor ?? o.fillColor ?? "#000",
          "line-opacity": o.strokeOpacity ?? 0.8,
          "line-width": o.strokeWeight ?? 1,
        },
      });
      if (o.clickable) {
        map.on("click", `${this.id}-fill`, this.onClick);
        map.on("mouseenter", `${this.id}-fill`, this.onEnter);
        map.on("mouseleave", `${this.id}-fill`, this.onLeave);
      }
    });
  }

  addListener(event: "click", fn: () => void): MapListener {
    if (event === "click") this.clickFns.push(fn);
    return { remove: () => (this.clickFns = this.clickFns.filter((f) => f !== fn)) };
  }

  /** setMap(null) removes the circle, as with google.maps.Circle. */
  setMap(m: null): void {
    if (m !== null) return;
    this.cancelReady();
    const map = this.map;
    this.map = null;
    if (!map || !map.getStyle()) return;
    map.off("click", `${this.id}-fill`, this.onClick);
    map.off("mouseenter", `${this.id}-fill`, this.onEnter);
    map.off("mouseleave", `${this.id}-fill`, this.onLeave);
    for (const l of [`${this.id}-line`, `${this.id}-fill`]) if (map.getLayer(l)) map.removeLayer(l);
    if (map.getSource(this.id)) map.removeSource(this.id);
  }
}

// ── Context ──────────────────────────────────────────────────────────────────
interface Registry {
  map: MapApi | null;
  setMap: (m: MapApi | null) => void;
}
const ProviderCtx = createContext<Registry | null>(null);
const MapCtx = createContext<MapApi | null>(null);

/** Replaces @vis.gl's <APIProvider>: lets siblings of <Map> (controls,
 *  handles) reach the map via useMap(). No API key — nothing is external. */
export function MapProvider({ children }: { children: ReactNode }) {
  const [map, setMap] = useState<MapApi | null>(null);
  return <ProviderCtx.Provider value={{ map, setMap }}>{children}</ProviderCtx.Provider>;
}

export function useMap(): MapApi | null {
  const inner = useContext(MapCtx);
  const reg = useContext(ProviderCtx);
  return inner ?? reg?.map ?? null;
}

// ── <Map> ────────────────────────────────────────────────────────────────────
export interface MapClickEvent {
  detail: { latLng: LatLngLiteral | null };
}

export function Map({
  defaultCenter,
  defaultZoom,
  className,
  draggableCursor,
  onClick,
  children,
}: {
  defaultCenter: LatLngLiteral;
  defaultZoom: number;
  className?: string;
  draggableCursor?: string;
  onClick?: (e: MapClickEvent) => void;
  children?: ReactNode;
  // Accepted for call-site compatibility; no effect with MapLibre.
  mapId?: string;
  gestureHandling?: string;
  disableDefaultUI?: boolean;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const reg = useContext(ProviderCtx);
  const [api, setApi] = useState<MapApi | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const onClickRef = useRef(onClick);
  useEffect(() => {
    onClickRef.current = onClick;
  });
  const init = useRef({ defaultCenter, defaultZoom });

  useEffect(() => {
    let disposed = false;
    let created: ML.Map | null = null;
    (async () => {
      try {
        const [lib, style] = await Promise.all([loadLib(), loadStyle()]);
        if (disposed || !containerRef.current) return;
        const { defaultCenter: c, defaultZoom: z } = init.current;
        const map = new lib.Map({
          container: containerRef.current,
          style,
          center: [c.lng, c.lat],
          zoom: z - ZOOM_OFFSET,
          attributionControl: { compact: true },
          dragRotate: true,
          pitchWithRotate: false,
          maxPitch: 0,
        });
        created = map;
        map.on("click", (e) => {
          // Clicks on markers / popups are theirs, not the map's (as in Google Maps).
          const t = e.originalEvent?.target as HTMLElement | null;
          if (t?.closest?.(".maplibregl-marker, .maplibregl-popup")) return;
          onClickRef.current?.({ detail: { latLng: { lat: e.lngLat.lat, lng: e.lngLat.lng } } });
        });
        const facade = new MapApi(map);
        setApi(facade);
        reg?.setMap(facade);
      } catch (e) {
        if (!disposed) setFailed((e as Error).message);
      }
    })();
    return () => {
      disposed = true;
      reg?.setMap(null);
      created?.remove();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (api) api.raw.getCanvas().style.cursor = draggableCursor ?? "";
  }, [api, draggableCursor]);

  return (
    <div className={className} style={{ background: "#f8f4f0" }}>
      {/* MapLibre owns this inner node; React children never render into it
          (markers/popups portal into their own elements). */}
      <div ref={containerRef} style={{ position: "absolute", inset: 0 }} />
      {failed && (
        <div className="absolute inset-0 flex items-center justify-center text-xs text-gray-500" style={{ padding: 16 }}>
          Map unavailable ({failed}). All other features keep working.
        </div>
      )}
      {api && <MapCtx.Provider value={api}>{children}</MapCtx.Provider>}
    </div>
  );
}

// ── <AdvancedMarker> ─────────────────────────────────────────────────────────
export interface MarkerDragEndEvent {
  latLng: { lat(): number; lng(): number } | null;
}
export interface MarkerHandle {
  readonly element: HTMLElement;
}

function styleMarkerElement(el: HTMLElement, title: string | undefined, zIndex: number | undefined, interactive: boolean) {
  el.title = title ?? "";
  el.style.zIndex = zIndex != null ? String(zIndex) : "";
  el.style.cursor = interactive ? "pointer" : "";
}

export const AdvancedMarker = forwardRef<
  MarkerHandle,
  {
    position: LatLngLiteral;
    title?: string;
    zIndex?: number;
    draggable?: boolean;
    onClick?: () => void;
    onDragEnd?: (e: MarkerDragEndEvent) => void;
    children?: ReactNode;
  }
>(function AdvancedMarker({ position, title, zIndex, draggable, onClick, onDragEnd, children }, ref) {
  const map = useMap();
  const [el] = useState(() => (typeof document !== "undefined" ? document.createElement("div") : null));
  const markerRef = useRef<ML.Marker | null>(null);
  const cbs = useRef({ onClick, onDragEnd });
  useEffect(() => {
    cbs.current = { onClick, onDragEnd };
  });

  useImperativeHandle(ref, () => ({ element: el as HTMLElement }), [el]);

  useEffect(() => {
    if (!map || !el || !mlib) return;
    // Google AdvancedMarker anchors its content bottom-centre at the position.
    const m = new mlib.Marker({ element: el, anchor: "bottom", draggable: !!draggable })
      .setLngLat([position.lng, position.lat])
      .addTo(map.raw);
    const click = (ev: MouseEvent) => {
      if (!cbs.current.onClick) return;
      ev.stopPropagation();
      cbs.current.onClick();
    };
    el.addEventListener("click", click);
    m.on("dragend", () => {
      const ll = m.getLngLat();
      cbs.current.onDragEnd?.({ latLng: { lat: () => ll.lat, lng: () => ll.lng } });
    });
    markerRef.current = m;
    return () => {
      el.removeEventListener("click", click);
      m.remove();
      markerRef.current = null;
    };
    // position handled below; draggable is fixed per marker in this app
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [map, el]);

  useEffect(() => {
    markerRef.current?.setLngLat([position.lng, position.lat]);
  }, [position.lat, position.lng]);

  useEffect(() => {
    if (el) styleMarkerElement(el, title, zIndex, !!onClick || !!draggable);
  }, [el, title, zIndex, draggable, onClick]);

  return el ? createPortal(children, el) : null;
});

// ── <InfoWindow> ─────────────────────────────────────────────────────────────
export function InfoWindow({
  position,
  onClose,
  children,
}: {
  position: LatLngLiteral;
  onClose?: () => void;
  shouldFocus?: boolean;
  children?: ReactNode;
}) {
  const map = useMap();
  const [el] = useState(() => (typeof document !== "undefined" ? document.createElement("div") : null));
  const popupRef = useRef<ML.Popup | null>(null);
  const onCloseRef = useRef(onClose);
  useEffect(() => {
    onCloseRef.current = onClose;
  });

  useEffect(() => {
    if (!map || !el || !mlib) return;
    const p = new mlib.Popup({ closeButton: true, closeOnClick: false, focusAfterOpen: false, maxWidth: "300px", offset: 12 })
      .setDOMContent(el)
      .setLngLat([position.lng, position.lat])
      .addTo(map.raw);
    let programmatic = false;
    p.on("close", () => {
      if (!programmatic) onCloseRef.current?.();
    });
    popupRef.current = p;
    return () => {
      programmatic = true;
      p.remove();
      popupRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [map, el]);

  useEffect(() => {
    popupRef.current?.setLngLat([position.lng, position.lat]);
  }, [position.lat, position.lng]);

  return el ? createPortal(children, el) : null;
}

// ── <Polyline> ───────────────────────────────────────────────────────────────
export function Polyline({
  path,
  strokeColor = "#2563eb",
  strokeWeight = 4,
  strokeOpacity = 0.85,
}: {
  path: LatLngLiteral[];
  strokeColor?: string;
  strokeWeight?: number;
  strokeOpacity?: number;
}) {
  const map = useMap();
  const [id] = useState(() => nextId("line"));

  useEffect(() => {
    if (!map) return;
    const raw = map.raw;
    const data: GeoJSON.Feature<GeoJSON.LineString> = {
      type: "Feature",
      properties: {},
      geometry: { type: "LineString", coordinates: path.map((p) => [p.lng, p.lat]) },
    };
    const cancel = whenStyleReady(raw, () => {
      const src = raw.getSource(id) as ML.GeoJSONSource | undefined;
      if (src) {
        src.setData(data);
        raw.setPaintProperty(id, "line-color", strokeColor);
        raw.setPaintProperty(id, "line-width", strokeWeight);
        raw.setPaintProperty(id, "line-opacity", strokeOpacity);
        return;
      }
      raw.addSource(id, { type: "geojson", data });
      raw.addLayer({
        id,
        type: "line",
        source: id,
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": strokeColor, "line-width": strokeWeight, "line-opacity": strokeOpacity },
      });
    });
    return cancel;
  }, [map, id, path, strokeColor, strokeWeight, strokeOpacity]);

  useEffect(() => {
    if (!map) return;
    const raw = map.raw;
    return () => {
      if (!raw.getStyle()) return;
      if (raw.getLayer(id)) raw.removeLayer(id);
      if (raw.getSource(id)) raw.removeSource(id);
    };
  }, [map, id]);

  return null;
}
