# One-shot OSM POI extractor (deploy/ts.sh osm-pois). Not a long-running service.
FROM python:3.12.8-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends libexpat1 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore osmium==4.0.2
COPY extract_pois.py /app/extract_pois.py
USER 10001
ENTRYPOINT ["python", "-I", "/app/extract_pois.py"]
