"""Demo login: one username and password, with server-side sessions in a cookie.

For demos only. The credentials come from KB_LOGIN_USER and KB_LOGIN_PASSWORD and
default to test / test, with a warning at startup. Before real users get access,
replace this with single sign-on (for example at a reverse proxy) and give each
person their own conversation.

Sessions are random IDs kept in memory, so restarting the server signs everyone out.
The cookie is HttpOnly (page scripts can't read it) and SameSite=Strict (other
sites can't make the browser send it), and Secure when the app is served over HTTPS.
"""
from __future__ import annotations

import hmac
import logging
import os
import secrets
import threading
import time
from typing import Dict, Optional, Tuple

from starlette.requests import Request
from starlette.responses import Response

COOKIE = "kb_session"
SESSION_SECONDS = 8 * 3600
DEFAULT_USER = "test"
DEFAULT_PASSWORD = "test"  # noqa: S105 - demo default; startup warns and VM preflight refuses it

log = logging.getLogger("kb")


def credentials() -> Tuple[str, str]:
    return (
        os.environ.get("KB_LOGIN_USER") or DEFAULT_USER,
        os.environ.get("KB_LOGIN_PASSWORD") or DEFAULT_PASSWORD,
    )


def using_default_credentials() -> bool:
    return credentials() == (DEFAULT_USER, DEFAULT_PASSWORD)


def check_password(username: str, password: str) -> bool:
    user, pw = credentials()
    # Compare both in constant time, and always both, so timing doesn't show which one was wrong.
    ok_user = hmac.compare_digest(username.encode(), user.encode())
    ok_pw = hmac.compare_digest(password.encode(), pw.encode())
    return ok_user and ok_pw


class Sessions:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: Dict[str, Tuple[str, float]] = {}

    def create(self, username: str) -> str:
        sid = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            # Drop expired sessions so the table can't grow forever.
            self._sessions = {k: v for k, v in self._sessions.items() if v[1] > now}
            self._sessions[sid] = (username, now + SESSION_SECONDS)
        return sid

    def user(self, sid: Optional[str]) -> Optional[str]:
        if not sid:
            return None
        with self._lock:
            entry = self._sessions.get(sid)
            if not entry:
                return None
            if entry[1] <= time.time():
                del self._sessions[sid]
                return None
            return entry[0]

    def end(self, sid: Optional[str]) -> None:
        if sid:
            with self._lock:
                self._sessions.pop(sid, None)

    def clear(self) -> None:
        with self._lock:
            self._sessions.clear()


SESSIONS = Sessions()


def current_user(request: Request) -> Optional[str]:
    return SESSIONS.user(request.cookies.get(COOKIE))


def set_session_cookie(response: Response, request: Request, sid: str) -> None:
    response.set_cookie(
        COOKIE, sid, max_age=SESSION_SECONDS, path="/", httponly=True, samesite="strict",
        secure=request.url.scheme == "https",
    )


def clear_session_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict", secure=request.url.scheme == "https")
