"""Filesystem helpers shared by the CLI and the server."""
from __future__ import annotations

import os
from pathlib import Path


def private_dir(path: Path | str) -> Path:
    """Create a folder only its owner can read or write (0700), and tighten it if it exists.

    Index, cache and state folders hold document text and answers, so they
    should not be readable or writable by other local users.
    """
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        if path.stat().st_uid == os.getuid():
            # 0700 is the strictest usable mode for a directory (owner only; x lets the owner enter it).
            # Semgrep's suggested 0644 would make document text readable by every local user.
            os.chmod(path, 0o700)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
    except (AttributeError, OSError):  # os.getuid is missing on Windows
        pass
    return path
