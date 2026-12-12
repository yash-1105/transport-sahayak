#!/usr/bin/env bash
# Regenerate deploy/backend-requirements.lock from requirements.txt inside the
# SAME base image the backend uses (so wheels/resolution match the container).
set -euo pipefail
cd "$(dirname "$0")/../.."
sudo docker run --rm -v "$PWD/requirements.txt:/r.txt:ro" python:3.12.8-slim-bookworm \
  sh -c 'pip install -q --disable-pip-version-check -r /r.txt >/dev/null && pip freeze --disable-pip-version-check' \
  > deploy/backend-requirements.lock
echo "wrote deploy/backend-requirements.lock ($(wc -l < deploy/backend-requirements.lock) pins)"
