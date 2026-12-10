"""KB_DATA_DIR moves every piece of state (documents, index, cache, .kb) under one folder."""
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

PROBE = """
import json
from config import cfg
from server import kb, settings, audit
print(json.dumps({
    "files": str(kb.FILES_DIR), "index": str(kb.INDEX_DIR), "cache": str(cfg.cache_dir),
    "state": str(settings.STATE_DIR), "audit": str(audit.AUDIT_FILE),
}))
"""


def _paths(env_extra):
    env = {**os.environ, "GEMINI_API_KEY": "test-key-not-used", **env_extra}
    out = subprocess.run([sys.executable, "-c", PROBE], cwd=REPO, env=env,
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out.strip().splitlines()[-1])


def test_data_dir_moves_all_state(tmp_path):
    paths = _paths({"KB_DATA_DIR": str(tmp_path)})
    for name, p in paths.items():
        assert Path(p).is_relative_to(tmp_path), (name, p)
    # The index swap uses os.replace from .index.tmp into .index, so both must share a folder.
    assert Path(paths["index"]).parent == tmp_path


def test_default_is_project_folder():
    env = {k: v for k, v in os.environ.items() if k != "KB_DATA_DIR"}
    env["KB_DATA_DIR"] = ""
    paths = _paths(env)
    assert Path(paths["files"]) == REPO / "files"
    assert Path(paths["index"]) == REPO / ".index"
    assert Path(paths["state"]) == REPO / ".kb"
