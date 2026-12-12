"use client";

import { useState } from "react";
import { useMap, useMapKind, setMapType } from "@/components/map/mapkit";
import { useMapProviderStore } from "@/store/mapProviderStore";
import { C, SHADOW } from "@/lib/design";

// Top-right map control stack: zoom in / zoom out / reset-north, plus my
// location, and — on the Google map only — Live traffic and Map/Satellite.
// White rounded cards of 36×34 buttons separated by hairlines (design handoff).
//
// Live traffic toggles Google's TrafficLayer (rendered inside <Map> by
// MapView); it only attaches/detaches the overlay — the map is never
// recreated and no extra API request is made. On the self-hosted fallback map
// there is no traffic source, so the toggle is not offered at all.
export default function MapControls({ onLocate }: { onLocate?: (p: { lat: number; lng: number }) => void }) {
  const map = useMap();
  const kind = useMapKind();
  const trafficOn = useMapProviderStore((s) => s.trafficOn);
  const setTraffic = useMapProviderStore((s) => s.setTraffic);
  const [satellite, setSatellite] = useState(false);
  const [locating, setLocating] = useState(false);
  const [locError, setLocError] = useState<string | null>(null);

  const zoom = (delta: number) => {
    if (!map) return;
    const z = map.getZoom() ?? 8;
    map.setZoom(z + delta);
  };
  const resetNorth = () => {
    if (!map) return;
    map.setHeading(0);
    map.setTilt(0);
  };
  const toggleSatellite = () => {
    const next = !satellite;
    setSatellite(next);
    setMapType(map, next ? "hybrid" : "roadmap");
  };
  const locate = () => {
    if (!navigator.geolocation) {
      setLocError("Location not supported");
      return;
    }
    setLocating(true);
    setLocError(null);
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setLocating(false);
        const p = { lat: pos.coords.latitude, lng: pos.coords.longitude };
        onLocate?.(p);
        if (map) {
          map.panTo(p);
          if ((map.getZoom() ?? 0) < 14) map.setZoom(15);
        }
      },
      () => {
        setLocating(false);
        setLocError("Location unavailable");
      },
      { timeout: 10000, maximumAge: 30000, enableHighAccuracy: true },
    );
  };

  const btn: React.CSSProperties = {
    width: 36,
    height: 34,
    border: "none",
    background: "#fff",
    cursor: "pointer",
    color: C.body,
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
  };
  const hairline: React.CSSProperties = { height: 1, background: "#EDEAE2" };
  const card: React.CSSProperties = { background: "#fff", border: `1px solid ${C.border}`, borderRadius: 10, boxShadow: SHADOW.mapControl };

  return (
    <div className="absolute right-4 top-4 z-[500] flex flex-col items-end" style={{ gap: 8 }}>
      <div className="flex flex-col overflow-hidden" style={card}>
        {/* Zoom +/− are hidden on mobile — pinch-to-zoom is the norm on phones,
            so the control shrinks to just the reset-north (N) button there. */}
        <div className="hidden sm:flex sm:flex-col">
          <button style={{ ...btn, fontSize: 17 }} onClick={() => zoom(1)} aria-label="Zoom in" title="Zoom in">+</button>
          <div style={hairline} />
          <button style={{ ...btn, fontSize: 17 }} onClick={() => zoom(-1)} aria-label="Zoom out" title="Zoom out">−</button>
          <div style={hairline} />
        </div>
        <button style={{ ...btn, fontSize: 12, fontWeight: 600, color: C.blue }} onClick={resetNorth} aria-label="Reset north" title="Reset north">N</button>
        <div style={hairline} />
        <button style={btn} onClick={locate} aria-label="Show my location" title={locError ?? "Show my location"} disabled={locating}>
          {locating ? (
            <span className="inline-block w-3.5 h-3.5 rounded-full animate-spin" style={{ border: "1.5px solid #d1d5db", borderTopColor: C.blue }} />
          ) : (
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke={locError ? C.red : C.blue} strokeWidth="2" aria-hidden="true">
              <circle cx="12" cy="12" r="4" />
              <path d="M12 2v3M12 19v3M2 12h3M19 12h3" />
            </svg>
          )}
        </button>
      </div>

      {kind === "google" && (
        <div className="flex flex-col overflow-hidden" style={card}>
          <button
            style={{ ...btn, width: "auto", padding: "0 10px", gap: 6, fontSize: 11.5, fontWeight: 600, color: trafficOn ? "#fff" : C.body, background: trafficOn ? C.blue : "#fff" }}
            onClick={() => setTraffic(!trafficOn)}
            aria-pressed={trafficOn}
            title="Google real-time traffic overlay (where Google has coverage)"
          >
            <svg width="12" height="16" viewBox="0 0 12 18" aria-hidden="true">
              <rect x="0.5" y="0.5" width="11" height="17" rx="3" fill="none" stroke="currentColor" />
              <circle cx="6" cy="4.5" r="2" fill={trafficOn ? "#fca5a5" : "#dc2626"} />
              <circle cx="6" cy="9" r="2" fill={trafficOn ? "#fde68a" : "#f59e0b"} />
              <circle cx="6" cy="13.5" r="2" fill={trafficOn ? "#bbf7d0" : "#16a34a"} />
            </svg>
            Live traffic
          </button>
          <div style={hairline} />
          <button
            style={{ ...btn, width: "auto", padding: "0 10px", fontSize: 11.5, fontWeight: 600 }}
            onClick={toggleSatellite}
            aria-pressed={satellite}
            title="Switch between road map and satellite imagery"
          >
            {satellite ? "Map" : "Satellite"}
          </button>
        </div>
      )}

      {kind === "google" && trafficOn && (
        <div style={{ ...card, padding: "6px 9px", fontSize: 10.5, color: C.secondary, lineHeight: 1.3 }}>
          <div className="flex items-center" style={{ gap: 4 }}>
            <span>Fast</span>
            {["#16a34a", "#f59e0b", "#dc2626", "#7f1d1d"].map((c) => (
              <span key={c} style={{ width: 14, height: 4, borderRadius: 2, background: c }} />
            ))}
            <span>Slow</span>
          </div>
          <div style={{ color: C.muted, marginTop: 2 }}>Live traffic · Google</div>
        </div>
      )}

      {kind === "local" && (
        <div style={{ ...card, padding: "5px 9px", fontSize: 10.5, color: C.muted, maxWidth: 170, lineHeight: 1.35 }} title="Google Maps is unavailable; the self-hosted OpenStreetMap map is shown">
          Offline map (OpenStreetMap) · no live traffic
        </div>
      )}
    </div>
  );
}
