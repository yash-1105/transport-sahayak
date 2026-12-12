"use client";

import React, { useEffect, useMemo, useState } from "react";
import Supercluster from "supercluster";
import { AdvancedMarker, useMap } from "@/components/map/maplibre";

// A layer of map markers that clusters into category-coloured count badges
// (supercluster — replaced @googlemaps/markerclusterer in the 2026-12
// self-hosted migration). One index per layer keeps every cluster badge a
// single category colour (matching the design's per-category count badges).
// Individual markers keep their rich custom pins + click-to-open-InfoWindow
// behaviour; clustering only hides/shows them as the map zooms. Clicking a
// badge zooms in to expand it, as the Google clusterer did.

export interface ClusterItem {
  key: string;
  position: { lat: number; lng: number };
  title?: string;
  onClick?: () => void;
  pin: React.ReactNode;
}

type Props = { key: string; index: number };

// Cluster badge: min 26px circle, category colour, 2px white ring, white 11/700
// text — per the design handoff.
function ClusterBadge({ count, color }: { count: number; color: string }) {
  const size = Math.max(26, 26 + Math.min(18, Math.log2(count + 1) * 5));
  return (
    <div
      style={{
        width: size,
        height: size,
        borderRadius: "50%",
        background: color,
        border: "2px solid #fff",
        boxShadow: "0 2px 6px rgba(28,36,52,.3)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        color: "#fff",
        fontSize: 11,
        fontWeight: 700,
        fontFamily: "'IBM Plex Sans',sans-serif",
        cursor: "pointer",
        // Badges are centred on the cluster point (the marker anchors bottom).
        transform: `translateY(${size / 2}px)`,
      }}
    >
      {count}
    </div>
  );
}

export default function ClusteredLayer({ items, color }: { items: ClusterItem[]; color: string }) {
  const map = useMap();
  const [view, setView] = useState<{ bbox: [number, number, number, number]; zoom: number } | null>(null);

  // Re-cluster on every settled camera change.
  useEffect(() => {
    if (!map) return;
    const update = () => {
      const b = map.raw.getBounds();
      setView({
        bbox: [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()],
        zoom: Math.floor(map.raw.getZoom()),
      });
    };
    update();
    const l = map.addListener("moveend", update);
    return () => l.remove();
  }, [map]);

  const index = useMemo(() => {
    const sc = new Supercluster<Props, Record<string, never>>({ radius: 60, maxZoom: 15, extent: 512 });
    sc.load(
      items.map((it, i) => ({
        type: "Feature" as const,
        properties: { key: it.key, index: i },
        geometry: { type: "Point" as const, coordinates: [it.position.lng, it.position.lat] },
      })),
    );
    return sc;
  }, [items]);

  const features = useMemo(() => (view ? index.getClusters(view.bbox, view.zoom) : []), [index, view]);

  return (
    <>
      {features.map((f) => {
        const [lng, lat] = f.geometry.coordinates;
        const p = f.properties as Props & { cluster?: boolean; cluster_id?: number; point_count?: number };
        if (p.cluster && p.cluster_id != null) {
          const id = p.cluster_id;
          return (
            <AdvancedMarker
              key={`c-${id}`}
              position={{ lat, lng }}
              zIndex={1000 + (p.point_count ?? 0)}
              onClick={() => {
                if (!map) return;
                const z = Math.min(index.getClusterExpansionZoom(id), 18);
                map.raw.easeTo({ center: [lng, lat], zoom: z, duration: 350 });
              }}
            >
              <ClusterBadge count={p.point_count ?? 0} color={color} />
            </AdvancedMarker>
          );
        }
        const it = items[p.index];
        if (!it) return null;
        return (
          <AdvancedMarker key={it.key} position={it.position} title={it.title} onClick={it.onClick}>
            {it.pin}
          </AdvancedMarker>
        );
      })}
    </>
  );
}
