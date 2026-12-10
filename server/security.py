"""Request checks for the HTTP API: allowed hosts, an API token, same-origin checks,
rate limits, a daily cap and security headers.

The API has no login, so these checks keep other websites (and other machines,
when it is only bound to localhost) from using it through a visitor's browser.

Every /api request must carry the API token in the X-KB-Token header. The server
puts the token into the index.html it serves, so the real UI has it. A page on
another site can't read that file (the Host check stops DNS rebinding, and the API
never grants CORS), and a custom header can't be added to a cross-site form.
"""
from __future__ import annotations

import hmac
import os
import re
import secrets
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Deque, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from server import auth

TOKEN_HEADER = "x-kb-token"  # noqa: S105 - a header name, not a secret
# A new random token on every start, unless KB_API_TOKEN sets one (for scripts and the Vite dev server).
API_TOKEN = os.environ.get("KB_API_TOKEN") or secrets.token_urlsafe(32)

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
JSON_ROUTES = {("POST", "/api/ask"), ("PUT", "/api/settings"), ("POST", "/api/settings/estimate"), ("POST", "/api/login")}
# The only API routes that work without a signed-in session.
PUBLIC_ROUTES = {("POST", "/api/login"), ("POST", "/api/logout")}

CSP = (
    "default-src 'self'; img-src 'self' data:; font-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


def allowed_hosts() -> List[str]:
    """Host names the server answers to (KB_ALLOWED_HOSTS, comma-separated). Blocks DNS rebinding."""
    raw = os.environ.get("KB_ALLOWED_HOSTS", "127.0.0.1,localhost")
    return [h.strip() for h in raw.split(",") if h.strip()]


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _error(status: int, message: str, retry_after: Optional[int] = None) -> JSONResponse:
    headers = {**SECURITY_HEADERS, "Content-Security-Policy": CSP, "Cache-Control": "no-store"}
    if retry_after:
        headers["Retry-After"] = str(retry_after)
    return JSONResponse({"detail": {"message": message}}, status_code=status, headers=headers)


class RateLimiter:
    """Sliding-window limit per client and bucket, kept in memory."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: Dict[Tuple[str, str], Deque[float]] = {}

        self._day: Tuple[str, int] = ("", 0)

    def check(self, bucket: str, client: str, limit: int, window: float, daily_cap: int) -> Optional[Tuple[str, int]]:
        """None if allowed (and counted); else (message, seconds to wait)."""
        now = time.monotonic()
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self._lock:
            hits = self._hits.setdefault((bucket, client), deque())
            while hits and hits[0] <= now - window:
                hits.popleft()
            if limit > 0 and len(hits) >= limit:
                return "Too many requests. Wait a minute, then try again.", max(1, int(window - (now - hits[0])) + 1)
            # One cap for all clients together, so many clients can't add up to an unbounded bill.
            day, count = self._day
            count = count + 1 if day == today else 1
            if daily_cap > 0 and count > daily_cap:
                return "The daily request limit for this knowledge base was reached. Try again tomorrow.", 3600
            self._day = (today, count)
            hits.append(now)
            return None


def _limits() -> Dict[str, Tuple[int, float]]:
    return {
        # Each question costs one or more Gemini calls (more with reranking).
        "ask": (_int_env("KB_ASK_PER_MINUTE", 20), 60.0),
        # Indexing embeds every passage again, so it is the costliest action. Settings
        # changes can start a rebuild, and deletes rebuild the index too.
        "index": (_int_env("KB_INDEX_PER_10_MINUTES", 6), 600.0),
        # Slows down password guessing. Not part of the daily cap, so guessing can't lock others out.
        "login": (_int_env("KB_LOGIN_PER_MINUTE", 10), 60.0),
    }


_DOC_ROUTE = re.compile(r"^/api/documents/[^/]+(/reindex)?$")


def _bucket(method: str, path: str) -> str:
    if method == "POST" and path == "/api/login":
        return "login"
    if method == "POST" and path == "/api/ask":
        return "ask"
    if method == "POST" and path in ("/api/reindex", "/api/documents"):
        return "index"
    if method == "PUT" and path == "/api/settings":
        return "index"
    if method in ("POST", "DELETE") and _DOC_ROUTE.match(path) and (method == "DELETE" or path.endswith("/reindex")):
        return "index"
    return ""


def _token_ok(request: Request) -> bool:
    supplied = request.headers.get(TOKEN_HEADER, "")
    return hmac.compare_digest(supplied.encode(), API_TOKEN.encode())


def _same_origin(request: Request) -> bool:
    """True when Origin (or Referer) is missing or names this server's own host and port."""
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source:
        return True  # not sent by a browser page; the custom header check still applies
    if source == "null":
        return False
    parts = urlsplit(source)
    return parts.netloc.lower() == request.headers.get("host", "").lower()


LIMITER = RateLimiter()


def make_middleware(docs_enabled: bool):
    limiter = LIMITER

    async def security_middleware(request: Request, call_next) -> Response:
        method, path = request.method, request.url.path
        is_api = path.startswith("/api/") and not (docs_enabled and path in ("/api/docs", "/api/openapi.json", "/api/docs/oauth2-redirect"))
        if (is_api or method in UNSAFE_METHODS) and not _same_origin(request):
            return _error(403, "Requests from other websites are not allowed.")
        if is_api:
            if not _token_ok(request):
                return _error(401, "Missing or invalid API token. Reload the page, or send the X-KB-Token header.")
            if (method, path) in JSON_ROUTES:
                ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
                if ctype != "application/json":
                    return _error(415, "Send the request body as application/json.")
            bucket = _bucket(method, path)
            if bucket:
                limit, window = _limits()[bucket]
                # Behind a reverse proxy, run uvicorn with --proxy-headers so this is the real client.
                client = request.client.host if request.client else "unknown"
                cap = 0 if bucket == "login" else _int_env("KB_DAILY_REQUEST_CAP", 1000)
                refused = limiter.check(bucket, client, limit, window, cap)
                if refused:
                    return _error(429, refused[0], refused[1])
            user = auth.current_user(request)
            if user is None and (method, path) not in PUBLIC_ROUTES:
                return _error(401, "Sign in to use the knowledge base.")
            request.state.user = user

        response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        # Swagger UI loads its scripts from a CDN, so it gets no CSP (it is off unless KB_API_DOCS=1).
        if not (docs_enabled and path in ("/api/docs", "/api/docs/oauth2-redirect")):
            response.headers.setdefault("Content-Security-Policy", CSP)
        if path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    return security_middleware
