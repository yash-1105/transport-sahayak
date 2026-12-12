"""Extract responder/service POIs from the regional OpenStreetMap extract.

Replaces the Google Places nearby-search fan-out as the ingestion SOURCE for
the Aggregator responder registry (the registry itself stays authoritative —
src/lib/aggregator/osmSync.ts upserts this file's records into it).

Runs fully offline against the locally downloaded Geofabrik extract (no
Overpass / public Nominatim load). Scope matches the former Google sync:
everything within CORRIDOR_WAYPOINT_RADIUS_M (8 km) of a Guwahati corridor
waypoint (src/lib/corridorWaypoints.ts — keep the two lists in sync).

Only the minimum served fields are kept (OSM element id, name, coordinates,
address, phone, facility type). Data © OpenStreetMap contributors, ODbL 1.0 —
the app shows the attribution wherever these records are displayed.

Usage (deploy/ts.sh osm-pois):
    python extract_pois.py /osm/region.osm.pbf /out/pois.json
"""
import json
import math
import sys
import time

import osmium

WAYPOINTS = [
    (26.099, 91.862), (26.121, 91.821), (26.154, 91.782), (26.168, 91.754),
    (26.181, 91.751), (26.150, 91.696), (26.143, 91.644), (26.105, 91.713),
]
RADIUS_KM = 8.0

# OSM tags -> the registry's place types (same five layers Google fed).
def place_type(tags):
    a = tags.get("amenity")
    if a == "hospital":
        return "hospital"
    if tags.get("healthcare") == "hospital":
        return "hospital"
    if a == "police":
        return "police"
    if a == "pharmacy" or tags.get("healthcare") == "pharmacy" or tags.get("shop") == "chemist":
        return "pharmacy"
    if a == "fuel":
        return "gas_station"
    if tags.get("shop") in ("car_repair", "motorcycle_repair", "tyres") or a == "vehicle_inspection":
        return "car_repair"
    if tags.get("craft") == "car_repair":
        return "car_repair"
    return None


def hav_km(lat1, lng1, lat2, lng2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def in_scope(lat, lng):
    return any(hav_km(lat, lng, wl, wg) <= RADIUS_KM for wl, wg in WAYPOINTS)


def address(tags):
    parts = [tags.get(k) for k in ("addr:housenumber", "addr:street", "addr:suburb",
                                    "addr:city", "addr:postcode")]
    parts = [p for p in parts if p]
    return ", ".join(parts) if parts else tags.get("addr:full", "")


class Handler(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.out = {}

    def _add(self, kind, oid, tags, lat, lng):
        t = place_type(tags)
        if not t:
            return
        name = tags.get("name:en") or tags.get("name")
        if not name or not in_scope(lat, lng):
            return
        phone = tags.get("phone") or tags.get("contact:phone") or tags.get("emergency:phone")
        key = f"{kind}/{oid}"
        self.out[key] = {
            "osmId": key,
            "placeType": t,
            "name": name.strip()[:200],
            "lat": round(lat, 6),
            "lng": round(lng, 6),
            "address": address(tags)[:300],
            "phone": (phone.split(";")[0].strip()[:40] if phone else None),
            "emergency": tags.get("emergency") == "yes" or None,
        }

    def node(self, n):
        if n.tags and n.location.valid():
            self._add("node", n.id, dict(n.tags), n.location.lat, n.location.lon)

    def area(self, a):
        tags = dict(a.tags)
        if not place_type(tags):
            return
        # Centroid of the outer ring (good enough for a marker).
        try:
            ring = next(iter(a.outer_rings()))
            pts = [(nd.lat, nd.lon) for nd in ring if nd.location.valid()]
        except Exception:
            return
        if not pts:
            return
        lat = sum(p[0] for p in pts) / len(pts)
        lng = sum(p[1] for p in pts) / len(pts)
        kind = "way" if a.from_way() else "relation"
        self._add(kind, a.orig_id(), tags, lat, lng)


def main(src, dst):
    t0 = time.time()
    h = Handler()
    h.apply_file(src, locations=True, idx="flex_mem")
    records = sorted(h.out.values(), key=lambda r: (r["placeType"], r["name"]))
    counts = {}
    for r in records:
        counts[r["placeType"]] = counts.get(r["placeType"], 0) + 1
    with open(dst, "w", encoding="utf-8") as f:
        json.dump({
            "source": "openstreetmap",
            "license": "ODbL-1.0",
            "attribution": "© OpenStreetMap contributors",
            "extractedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "scope": {"waypoints": WAYPOINTS, "radiusKm": RADIUS_KM},
            "records": records,
        }, f, ensure_ascii=False, indent=0)
    print(json.dumps({"records": len(records), "byType": counts, "seconds": round(time.time() - t0, 1)}))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
