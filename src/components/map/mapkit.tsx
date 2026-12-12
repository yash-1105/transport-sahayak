"use client";

// Provider-neutral map facade — the ONLY map module app code imports.
//
// <MapProvider> asks the server for a map-load ticket (/api/maps/session) and
// renders its subtree on Google Maps (default; @vis.gl/react-google-maps) or on
// the self-hosted MapLibre fallback (switched off / cap reached / Google auth,
// billing or load failure). Every component and hook below dispatches to the
// active implementation, so map features (markers, clustering, popups,
// polylines, circles, controls) work identically on both.
//
// Google-only features (TrafficLayer, map type, Places results, Google
// routes/addresses) render only on the Google map — Google Maps content is
// never drawn on the non-Google fallback map.

import React, { createContext, forwardRef, useContext, useEffect, useState, type ReactNode } from "react";
import * as L from "./maplibre";
import * as G from "./googlemap";
import { useMapProviderStore } from "@/store/mapProviderStore";
import type {
  AdvancedMarkerProps,
  CircleHandle,
  CircleOptions,
  InfoWindowProps,
  MapApi,
  MapKind,
  MapListener,
  MapProps,
  PolylineProps,
} from "./mapTypes";

export { LatLngBounds } from "./mapTypes";
export type { MapApi, MapKind, MapListener, LatLngLiteral, MapClickEvent, MarkerDragEndEvent } from "./mapTypes";

const KindCtx = createContext<MapKind>("local");
export const useMapKind = () => useContext(KindCtx);

/**
 * `primary` marks the main application map: its ticket decides the global
 * provider (and therefore whether Google routing / Places / addresses are used).
 */
export function MapProvider({ children, primary = false }: { children: ReactNode; primary?: boolean }) {
  const requestTicket = useMapProviderStore((s) => s.requestTicket);
  const globalProvider = useMapProviderStore((s) => s.provider);
  const globalReason = useMapProviderStore((s) => s.reason);
  const [ticket, setTicket] = useState<MapKind | null>(null);

  useEffect(() => {
    let alive = true;
    requestTicket(primary).then((p) => {
      if (alive) setTicket(p);
    });
    return () => {
      alive = false;
    };
    // One ticket per mounted map.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // A runtime Google failure (auth / billing / load) moves every map to local.
  const failed = globalProvider === "local" && !!globalReason && /failure|failed/.test(globalReason);
  const kind: MapKind | null = ticket === "google" && failed ? "local" : ticket;

  if (!kind) return <div className="absolute inset-0" style={{ background: "#eceae4" }} aria-busy="true" />;
  return (
    <KindCtx.Provider value={kind}>
      {kind === "google" ? (
        <G.GoogleMapProvider key="google">{children}</G.GoogleMapProvider>
      ) : (
        <L.MapProvider key="local">{children}</L.MapProvider>
      )}
    </KindCtx.Provider>
  );
}

export function useMap(): MapApi | null {
  const kind = useContext(KindCtx);
  const g = G.useGoogleMapFacade();
  const l = L.useMap();
  return kind === "google" ? g : l;
}

export function Map(props: MapProps) {
  return useContext(KindCtx) === "google" ? <G.Map {...props} /> : <L.Map {...props} />;
}

// eslint-disable-next-line @typescript-eslint/no-unused-vars -- ref kept for call-site compatibility
export const AdvancedMarker = forwardRef<unknown, AdvancedMarkerProps>(function AdvancedMarker(props, _ref) {
  return useContext(KindCtx) === "google" ? <G.AdvancedMarker {...props} /> : <L.AdvancedMarker {...props} />;
});

export function InfoWindow(props: InfoWindowProps) {
  return useContext(KindCtx) === "google" ? <G.InfoWindow {...props} /> : <L.InfoWindow {...props} />;
}

export function Polyline(props: PolylineProps) {
  return useContext(KindCtx) === "google" ? <G.Polyline {...props} /> : <L.Polyline {...props} />;
}

/** Google's real-time traffic overlay. Renders nothing on the local map
 *  (there is no traffic source there — none is ever implied). */
export function TrafficLayer({ on }: { on: boolean }) {
  return useContext(KindCtx) === "google" ? <G.TrafficLayer on={on} /> : null;
}

/** Imperative circle on whichever map `opts.map` is. */
export class Circle implements CircleHandle {
  private d: CircleHandle;
  constructor(opts: CircleOptions) {
    this.d =
      opts.map.kind === "google"
        ? new G.GoogleCircle(opts)
        : new L.Circle(opts);
  }
  addListener(event: "click", fn: () => void): MapListener {
    return this.d.addListener(event, fn);
  }
  setMap(m: null): void {
    this.d.setMap(m);
  }
}

/** Map type (road / satellite) — Google only; no-op on the local map. */
export function setMapType(map: MapApi | null, t: "roadmap" | "hybrid"): void {
  if (map?.kind === "google") (map as G.GoogleMapApi).setMapType(t);
}
