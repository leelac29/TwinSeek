# TwinSeek web app image: React UI built in a Node stage, served by FastAPI.
# All state (documents, index, cache, .kb) lives in /data, which deploy/ mounts as a volume.

# ---- Web UI -------------------------------------------------------------------
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# ---- Runtime ------------------------------------------------------------------
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    KB_DATA_DIR=/data

WORKDIR /app
COPY requirements.lock ./
RUN pip install --require-hashes -r requirements.lock

COPY config.py main.py ./
COPY core core
COPY rag rag
COPY server server
COPY --from=web /web/dist web/dist

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
 && mkdir -p /data && chown app:app /data && chmod 700 /data
USER app
VOLUME /data
EXPOSE 8000

# /healthz needs no token. 127.0.0.1 must be in KB_ALLOWED_HOSTS (deploy/ sets it).
HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import json,sys,urllib.request as u; sys.exit(0 if json.load(u.urlopen('http://127.0.0.1:8000/healthz', timeout=4)).get('ok') else 1)"]

# Bound to 0.0.0.0 inside the container only. The port is never published on the host:
# Caddy reaches it over the private compose network and terminates TLS.
# --proxy-headers so rate limits and the Secure cookie see the real client and https scheme.
CMD ["python", "-m", "uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
