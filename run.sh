#!/usr/bin/env bash
# Start the knowledge base web app on http://127.0.0.1:8000 (or $PORT).
#
# This script only runs the app. It never installs packages or builds the UI,
# so starting the service can't pull in new code. Set up once (or in CI):
#   python3.11 -m venv .venv
#   .venv/bin/pip install --require-hashes -r requirements.lock
#   (cd web && npm ci && npm run build)
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
  echo "No .venv found. Create it first:" >&2
  echo "  python3.11 -m venv .venv && .venv/bin/pip install --require-hashes -r requirements.lock" >&2
  exit 1
fi
if ! .venv/bin/python -c "import fastapi, uvicorn, multipart" 2>/dev/null; then
  echo "The server packages are missing. Install them from the lockfile:" >&2
  echo "  .venv/bin/pip install --require-hashes -r requirements.lock" >&2
  exit 1
fi

if [ ! -f web/dist/index.html ]; then
  echo "The web UI is not built. Build it first:  (cd web && npm ci && npm run build)" >&2
  exit 1
fi
if [ -n "$(find web/src web/index.html web/public -newer web/dist/index.html -print -quit 2>/dev/null)" ]; then
  echo "Note: web/src changed since the last build. Rebuild with: (cd web && npm run build)" >&2
fi

PORT="${PORT:-8000}"
echo "Knowledge base: http://127.0.0.1:${PORT}"
# Bound to localhost only: the API spends Gemini credits and accepts uploads, and has no login.
# To share it, put a reverse proxy with TLS and sign-in in front; don't change this to 0.0.0.0.
exec .venv/bin/python -m uvicorn server.app:app --host 127.0.0.1 --port "${PORT}"
