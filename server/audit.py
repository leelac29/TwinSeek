"""Append-only audit log of actions that change the knowledge base.

One JSON object per line in .kb/audit.log: time, client address, action, target
and details. Ship this file to central logging in a shared deployment.
"""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from typing import Any

from starlette.requests import Request

from core.fs import private_dir
from server.settings import STATE_DIR

AUDIT_FILE = STATE_DIR / "audit.log"
_lock = threading.Lock()


def digest(value: Any) -> str:
    """Short SHA-256 of a value, to record what changed without copying it into the log."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:16]


def record(request: Request, action: str, target: str = "", **details: Any) -> None:
    entry = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "user": getattr(request.state, "user", None),
        "client": request.client.host if request.client else None,
        "action": action,
        "target": target,
        **details,
    }
    line = json.dumps(entry, default=str) + "\n"
    with _lock:
        private_dir(STATE_DIR)
        with open(AUDIT_FILE, "a") as f:
            f.write(line)
