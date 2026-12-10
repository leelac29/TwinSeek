"""Answer cache in SQLite, with values stored as JSON.

This replaces diskcache, which stores values with pickle: anyone able to write
to the cache folder could have run code in the app. JSON can only hold data.
"""
from __future__ import annotations
import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional

from config import cfg
from core.fs import private_dir

DB_FILE = "answers.sqlite3"


class QueryCache:
    def __init__(self, cache_dir: Path = cfg.cache_dir, ttl: int = cfg.cache_ttl):
        private_dir(cache_dir)
        self._path = Path(cache_dir) / DB_FILE
        self._ttl = ttl
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(self._path), check_same_thread=False)
        with self._lock, self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS answers (key TEXT PRIMARY KEY, value TEXT NOT NULL, expires REAL NOT NULL)"
            )

    def _make_key(self, query: str, context: str = "") -> str:
        raw = json.dumps({"q": query.strip().lower(), "ctx": context}, sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()

    def get(self, query: str, context: str = "") -> Optional[Any]:
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM answers WHERE key = ? AND expires > ?", (self._make_key(query, context), time.time())
            ).fetchone()
        if not row:
            return None
        try:
            return json.loads(row[0])
        except ValueError:
            return None

    def set(self, query: str, answer: Any, context: str = "") -> None:
        value = json.dumps(answer)  # raises TypeError for anything that isn't plain data
        now = time.time()
        with self._lock, self._db:
            self._db.execute("DELETE FROM answers WHERE expires <= ?", (now,))
            self._db.execute(
                "INSERT OR REPLACE INTO answers (key, value, expires) VALUES (?, ?, ?)",
                (self._make_key(query, context), value, now + self._ttl),
            )

    def clear(self) -> None:
        with self._lock:
            with self._db:
                self._db.execute("DELETE FROM answers")
            self._db.execute("VACUUM")

    def stats(self) -> dict:
        with self._lock:
            (size,) = self._db.execute("SELECT COUNT(*) FROM answers WHERE expires > ?", (time.time(),)).fetchone()
        try:
            volume = self._path.stat().st_size
        except OSError:
            volume = 0
        return {"size": size, "volume_bytes": volume}
