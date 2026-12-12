# Transport Sahayak — FastAPI backend (voice/chat dispatchers, Saaras STT,
# severity engine, Exotel AgentStream). External AI: Novita + Sarvam only.
FROM python:3.12.8-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN useradd --create-home --uid 10001 app
WORKDIR /app

# Pinned, reproducible dependency set (regenerate with
# deploy/scripts/lock-backend-deps.sh after editing requirements.txt).
COPY requirements.txt deploy/backend-requirements.lock ./
RUN pip install -r backend-requirements.lock

COPY app.py ./
COPY severity_engine ./severity_engine
COPY integrations ./integrations

ARG GIT_COMMIT=unknown
ENV GIT_COMMIT=${GIT_COMMIT}
LABEL org.opencontainers.image.revision=${GIT_COMMIT}

USER app
EXPOSE 8000
# --proxy-headers: client IPs come from the stack's nginx (X-Forwarded-For).
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*", \
     "--ws-ping-interval", "20", "--ws-ping-timeout", "20", \
     "--timeout-graceful-shutdown", "10", "--no-server-header"]
