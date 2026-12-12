"use client";

// Google Maps JavaScript API implementation of the map facade (the DEFAULT map
// since the 2026-12 restoration), built on @vis.gl/react-google-maps — the same
// library the app used before the self-hosted migration. App code imports the
// provider-neutral facade from "@/components/map/mapkit".
//
//  * Browser key NEXT_PUBLIC_GOOGLE_MAPS_BROWSER_KEY (HTTP-referrer restricted
//    to the public hostname) and Map ID NEXT_PUBLIC_GOOGLE_MAPS_MAP_ID (needed
//    for Advanced Markers) are inlined at build time. The private server key is
//    never used here.
//  * Google's logo / attribution / terms links are rendered by the API itself
//    and are never hidden (disableDefaultUI only removes the stock controls —
//    the app draws its own zoom / north / map-type / traffic buttons).
//  * Auth / billing / load failures are reported to the map-provider store,
//    which swaps the whole map subtree to the self-hosted MapLibre fallback.

import React, { useEffect, useMemo, useRef, type ReactNode } from "react";
import {
  APIProvider,
  APIProviderContext,
  AdvancedMarker as GAdvancedMarker,
  GoogleMapsContext,
  InfoWindow as GInfoWindow,
  Map as GMap,
  Polyline as GPolyline,
  useApiLoadingStatus,
  APILoadingStatus,
} from "@vis.gl/react-google-maps";
import { useMapProviderStore } from "@/store/mapProviderStore";
import type {
  AdvancedMarkerProps,
  CircleHandle,
  CircleOptions,
  InfoWindowProps,
  LatLngBounds,
  LatLngLiteral,
  MapApi,
  MapListener,
  MapProps,
  PolylineProps,
} from "./mapTypes";

export const GOOGLE_BROWSER_KEY = process.env.NEXT_PUBLIC_GOOGLE_MAPS_BROWSER_KEY ?? "";
export const GOOGLE_MAP_ID = process.env.NEXT_PUBLIC_GOOGLE_MAPS_MAP_ID ?? "";

// ── Map facade ───────────────────────────────────────────────────────────────
export class GoogleMapApi implements MapApi {
  readonly kind = "google" as const;
  constructor(public readonly raw: google.maps.Map) {}
  getZoom(): number {
    return this.raw.getZoom() ?? 11;
  }
  setZoom(z: number): void {
    this.raw.setZoom(z);
  }
  getCenter(): { lat(): number; lng(): number } {
    const c = this.raw.getCenter();
    return { lat: () => c?.lat() ?? 0, lng: () => c?.lng() ?? 0 };
  }
  setCenter(p: LatLngLiteral): void {
    this.raw.setCenter(p);
  }
  panTo(p: LatLngLiteral): void {
    this.raw.panTo(p);
  }
  fitBounds(b: LatLngBounds, padding = 0): void {
    if (b.isEmpty()) return;
    this.raw.fitBounds(b.toLiteral(), padding);
  }
  getBoundsBox(): [number, number, number, number] | null {
    const b = this.raw.getBounds();
    if (!b) return null;
    const ne = b.getNorthEast();
    const sw = b.getSouthWest();
    let west = sw.lng();
    let east = ne.lng();
    if (west > east) {
      // Antimeridian — not reachable for this app's service area; widen.
      west = -180;
      east = 180;
    }
    return [west, sw.lat(), east, ne.lat()];
  }
  easeTo(center: LatLngLiteral, zoom: number): void {
    this.raw.panTo(center);
    this.raw.setZoom(zoom);
  }
  addListener(event: string, fn: () => void): MapListener {
    const l = this.raw.addListener(event, fn);
    return { remove: () => l.remove() };
  }
  addListenerOnce(event: string, fn: () => void): MapListener {
    const l = google.maps.event.addListenerOnce(this.raw, event, fn);
    return { remove: () => l.remove() };
  }
  setHeading(deg: number): void {
    this.raw.setHeading(deg);
  }
  setTilt(deg: number): void {
    this.raw.setTilt(deg);
  }
  /** Google-only: road map vs. satellite imagery with labels. */
  setMapType(t: "roadmap" | "hybrid"): void {
    this.raw.setMapTypeId(t);
  }
  getMapType(): string {
    return this.raw.getMapTypeId() ?? "roadmap";
  }
}

// One facade per google.maps.Map so effect dependencies stay stable.
const facades = new WeakMap<google.maps.Map, GoogleMapApi>();
function facadeFor(m: google.maps.Map | null): GoogleMapApi | null {
  if (!m) return null;
  let f = facades.get(m);
  if (!f) {
    f = new GoogleMapApi(m);
    facades.set(m, f);
  }
  return f;
}

/** Context-only re-implementation of @vis.gl's useMap (safe to call outside an
 *  <APIProvider>: returns null instead of logging an error). */
export function useGoogleMapFacade(): GoogleMapApi | null {
  const ctx = React.useContext(APIProviderContext);
  const inner = React.useContext(GoogleMapsContext);
  const m = inner?.map ?? ctx?.mapInstances?.default ?? null;
  return useMemo(() => facadeFor(m), [m]);
}

// ── Provider + failure detection ─────────────────────────────────────────────
function FailureWatcher() {
  const status = useApiLoadingStatus();
  const fail = useMapProviderStore((s) => s.googleFailed);
  useEffect(() => {
    if (status === APILoadingStatus.AUTH_FAILURE) fail("auth_failure");
    else if (status === APILoadingStatus.FAILED) fail("load_failed");
  }, [status, fail]);
  return null;
}

let authHookInstalled = false;
function installAuthFailureHook() {
  if (authHookInstalled || typeof window === "undefined") return;
  authHookInstalled = true;
  const w = window as unknown as { gm_authFailure?: () => void };
  const prev = w.gm_authFailure;
  // Called by the Maps JavaScript API on key / referrer / billing problems.
  w.gm_authFailure = () => {
    try {
      prev?.();
    } finally {
      useMapProviderStore.getState().googleFailed("auth_failure");
    }
  };
}

export function GoogleMapProvider({ children }: { children: ReactNode }) {
  installAuthFailureHook();
  const fail = useMapProviderStore((s) => s.googleFailed);
  return (
    <APIProvider
      apiKey={GOOGLE_BROWSER_KEY}
      region="IN"
      language="en"
      onError={() => fail("load_failed")}
    >
      <FailureWatcher />
      {children}
    </APIProvider>
  );
}

// ── <Map> ────────────────────────────────────────────────────────────────────
export function Map({ defaultCenter, defaultZoom, className, draggableCursor, onClick, children, gestureHandling }: MapProps) {
  return (
    <GMap
      mapId={GOOGLE_MAP_ID || undefined}
      defaultCenter={defaultCenter}
      defaultZoom={defaultZoom}
      gestureHandling={gestureHandling ?? "greedy"}
      disableDefaultUI
      clickableIcons={false}
      className={className}
      draggableCursor={draggableCursor || undefined}
      onClick={(e) => onClick?.({ detail: { latLng: e.detail.latLng ?? null } })}
    >
      {children}
    </GMap>
  );
}

// ── <AdvancedMarker> ─────────────────────────────────────────────────────────
export function AdvancedMarker({ position, title, zIndex, draggable, onClick, onDragEnd, children }: AdvancedMarkerProps) {
  return (
    <GAdvancedMarker
      position={position}
      title={title}
      zIndex={zIndex}
      draggable={draggable}
      onClick={onClick ? () => onClick() : undefined}
      onDragEnd={
        onDragEnd
          ? (e: google.maps.MapMouseEvent) =>
              onDragEnd({ latLng: e.latLng ? { lat: () => e.latLng!.lat(), lng: () => e.latLng!.lng() } : null })
          : undefined
      }
    >
      {children}
    </GAdvancedMarker>
  );
}

// ── <InfoWindow> ─────────────────────────────────────────────────────────────
export function InfoWindow({ position, onClose, shouldFocus, children }: InfoWindowProps) {
  return (
    <GInfoWindow
      position={position}
      pixelOffset={[0, -32]}
      shouldFocus={shouldFocus ?? false}
      maxWidth={300}
      onCloseClick={() => onClose?.()}
    >
      {children}
    </GInfoWindow>
  );
}

// ── <Polyline> ───────────────────────────────────────────────────────────────
export function Polyline({ path, strokeColor = "#2563eb", strokeWeight = 4, strokeOpacity = 0.85 }: PolylineProps) {
  return <GPolyline path={path} strokeColor={strokeColor} strokeWeight={strokeWeight} strokeOpacity={strokeOpacity} clickable={false} />;
}

// ── Circle (imperative) ──────────────────────────────────────────────────────
export class GoogleCircle implements CircleHandle {
  private c: google.maps.Circle;
  constructor(o: CircleOptions) {
    const map = (o.map as GoogleMapApi).raw;
    this.c = new google.maps.Circle({
      map,
      center: o.center,
      radius: o.radius,
      strokeColor: o.strokeColor,
      strokeOpacity: o.strokeOpacity,
      strokeWeight: o.strokeWeight,
      fillColor: o.fillColor,
      fillOpacity: o.fillOpacity,
      clickable: o.clickable ?? false,
      zIndex: o.zIndex,
    });
  }
  addListener(event: "click", fn: () => void): MapListener {
    const l = this.c.addListener(event, fn);
    return { remove: () => l.remove() };
  }
  setMap(m: null): void {
    this.c.setMap(m);
  }
}

// ── Live traffic (Google TrafficLayer) ───────────────────────────────────────
// One TrafficLayer per map, created lazily on first enable and then only
// attached/detached — toggling never recreates the map or the layer. The
// overlay is Google's real-time traffic; roads without coverage simply show
// no colour (nothing is drawn by us).
export function TrafficLayer({ on }: { on: boolean }) {
  const api = useGoogleMapFacade();
  const layerRef = useRef<google.maps.TrafficLayer | null>(null);
  useEffect(() => {
    if (!api) return;
    if (on) {
      layerRef.current ??= new google.maps.TrafficLayer({ autoRefresh: true });
      layerRef.current.setMap(api.raw);
    } else {
      layerRef.current?.setMap(null);
    }
  }, [api, on]);
  useEffect(
    () => () => {
      layerRef.current?.setMap(null);
      layerRef.current = null;
    },
    [],
  );
  return null;
}
