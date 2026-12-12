#!/usr/bin/env bash
# One-time (and periodic refresh) preparation of the self-hosted map/routing
# data under $TS_DATA_DIR (default: ../transport-sahayak-data). Nothing here is
# committed to Git (large, ODbL data). Re-run to refresh the OSM snapshot, then:
#   deploy/ts.sh up -d --force-recreate osrm proxy && deploy/ts.sh ingest-osm
# Nominatim re-imports only if its volume is dropped (see SELF_HOSTED_DEPLOYMENT.md).
#
# Region: Geofabrik "north-eastern-zone" (India NE incl. all of Assam, ~110 MB).
# Never imports a global dataset; never touches public tile servers.
# Resource caps: every container --cpus 2, bounded memory.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
D="${TS_DATA_DIR:-$(cd "$REPO/.." && pwd)/transport-sahayak-data}"
SUDO=""; docker info >/dev/null 2>&1 || SUDO="sudo"
step="${1:-all}"
mkdir -p "$D"/{osm,osrm,tiles,planetiler-sources,osm-pois,map-static/fonts,map-static/sprites,map-assets-dl}

need_space() { local free; free=$(df --output=avail -BG "$D" | tail -1 | tr -dc 0-9)
  [ "$free" -ge "$1" ] || { echo "Need >= ${1}G free on $(df --output=target "$D"|tail -1), have ${free}G" >&2; exit 1; }; }

if [[ $step == all || $step == osm ]]; then
  need_space 8
  cd "$D/osm"
  curl -sSfL -o north-eastern-zone-latest.osm.pbf https://download.geofabrik.de/asia/india/north-eastern-zone-latest.osm.pbf
  curl -sSfL -o north-eastern-zone-latest.osm.pbf.md5 https://download.geofabrik.de/asia/india/north-eastern-zone-latest.osm.pbf.md5
  md5sum -c north-eastern-zone-latest.osm.pbf.md5
  ln -f north-eastern-zone-latest.osm.pbf region.osm.pbf
fi

if [[ $step == all || $step == osrm ]]; then
  need_space 4
  cp "$D/osm/region.osm.pbf" "$D/osrm/region.osm.pbf"
  IMG=osrm/osrm-backend:v5.25.0   # must match docker-compose.yml's osrm image
  for cmd in "osrm-extract -p /opt/car.lua /data/region.osm.pbf" "osrm-partition /data/region.osrm" "osrm-customize /data/region.osrm"; do
    $SUDO docker run --rm --cpus 2 --memory 4g -v "$D/osrm:/data" $IMG $cmd
  done
  rm -f "$D/osrm/region.osm.pbf"
fi

if [[ $step == all || $step == tiles ]]; then
  need_space 6
  # OpenMapTiles-schema vector tiles for the region only (digest-pinned).
  $SUDO docker run --rm --cpus 2 --memory 5g -e JAVA_TOOL_OPTIONS="-Xmx3g" \
    -v "$D/osm:/osm:ro" -v "$D/planetiler-sources:/sources" -v "$D/tiles:/out" \
    openmaptiles/planetiler-openmaptiles@sha256:a2fd4881ae11d6e35e12c92052081e546cd6b31ba58cb7c80882a5db849c8957 \
    --osm-path=/osm/region.osm.pbf --download --download-dir=/sources --output=/out/region.pmtiles --force --threads=2
fi

if [[ $step == all || $step == static ]]; then
  # OSM Bright sprites (BSD-3 / CC-BY 4.0 © OpenMapTiles) + Noto Sans glyphs (OFL).
  cd "$D/map-assets-dl"
  curl -sSfL -o osm-bright.zip https://github.com/openmaptiles/osm-bright-gl-style/archive/refs/heads/gh-pages.zip
  curl -sSfL -o fonts.zip https://github.com/openmaptiles/fonts/releases/download/v2.0/v2.0.zip
  python3 -I - "$D" <<'PY'
import os, shutil, sys, zipfile
d = sys.argv[1]; out = os.path.join(d, "map-static")
z = zipfile.ZipFile(os.path.join(d, "map-assets-dl", "osm-bright.zip"))
for n in ("sprite.json", "sprite.png", "sprite@2x.json", "sprite@2x.png"):
    with z.open("osm-bright-gl-style-gh-pages/" + n) as s, open(os.path.join(out, "sprites", n), "wb") as t:
        shutil.copyfileobj(s, t)
f = zipfile.ZipFile(os.path.join(d, "map-assets-dl", "fonts.zip"))
for n in f.namelist():
    if n.split("/")[0] in ("Noto Sans Bold", "Noto Sans Italic", "Noto Sans Regular") and n.endswith(".pbf"):
        dest = os.path.join(out, "fonts", n); os.makedirs(os.path.dirname(dest), exist_ok=True)
        with f.open(n) as s, open(dest, "wb") as t:
            shutil.copyfileobj(s, t)
print("map-static ready")
PY
fi

if [[ $step == all || $step == pois ]]; then
  # Offline POI extraction (hospital/police/car_repair/pharmacy/fuel) for the
  # registry ingestion source. Then: deploy/ts.sh ingest-osm
  $SUDO docker build -q -t transport-sahayak-osm-pois:latest "$REPO/deploy/osm" >/dev/null
  $SUDO chown 10001 "$D/osm-pois"
  $SUDO docker run --rm --cpus 2 --memory 3g -v "$D/osm:/osm:ro" -v "$D/osm-pois:/out" \
    transport-sahayak-osm-pois:latest /osm/region.osm.pbf /out/pois.json
fi
echo "done: $step"
