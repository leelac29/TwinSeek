"""The pre-deployment audit must pass on this repo and must catch each regression it exists for.

Each negative test copies the project, breaks one thing the way a real change could, and checks
that the matching audit check fails with a useful message.
"""
import argparse
import importlib.util
import re
import shutil
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("predeploy_audit", REPO / "scripts" / "predeploy_audit.py")
audit = importlib.util.module_from_spec(spec)
sys.modules["predeploy_audit"] = audit  # dataclasses look the module up while it loads
spec.loader.exec_module(audit)

ARGS = argparse.Namespace(base=None, image=None)
CHECKS = {c.id: c for c in audit.CHECKS}


def run(check_id):
    res = audit.Result()
    CHECKS[check_id].fn(res, ARGS)
    return res


@pytest.fixture
def repo_copy(tmp_path, monkeypatch):
    dst = tmp_path / "repo"
    shutil.copytree(REPO, dst, ignore=shutil.ignore_patterns(
        ".git", ".venv", "node_modules", "dist", "files", ".index*", ".cache", ".kb", "__pycache__", ".pytest_cache"))
    monkeypatch.setattr(audit, "REPO", dst)
    monkeypatch.setattr(audit, "git", lambda *a: "")  # the copy is not a git repo

    def mutate(rel, old, new):
        p = dst / rel
        text = p.read_text()
        assert old in text, f"{old!r} not in {rel}"
        p.write_text(text.replace(old, new, 1))
    return mutate


@pytest.mark.parametrize("check_id", ["PD-02", "PD-03", "PD-04", "PD-05", "PD-07", "PD-08"])
def test_static_checks_pass_on_this_repo(check_id):
    res = run(check_id)
    assert res.problems == []


def test_route_probe_passes_and_counts_routes():
    res = run("PD-01")
    assert res.problems == []
    assert re.search(r"\d+ API route", res.notes[0])


def test_route_probe_catches_a_widened_public_allowlist(monkeypatch):
    from server import security
    monkeypatch.setattr(security, "PUBLIC_ROUTES", security.PUBLIC_ROUTES | {("GET", "/api/documents")})
    assert any("PUBLIC_ROUTES" in p for p in run("PD-01").problems)


def test_route_probe_catches_state_change_outside_api():
    import server.app as appmod
    appmod.app.add_api_route("/admin/wipe", lambda: {"ok": True}, methods=["POST"])
    try:
        assert any("POST /admin/wipe changes state outside /api" in p for p in run("PD-01").problems)
    finally:
        appmod.app.router.routes = [r for r in appmod.app.router.routes if getattr(r, "path", "") != "/admin/wipe"]


@pytest.mark.parametrize(("check_id", "rel", "old", "new", "expect"), [
    # M1: images back in rendered answers, remote images in CSP, raw HTML
    ("PD-02", "web/src/pages/Ask.jsx", "disallowedElements={['img']}", "", "drops <img>"),
    ("PD-02", "server/security.py", "img-src 'self' data:", "img-src 'self' data: https:", "img-src allows"),
    ("PD-02", "web/src/pages/Ask.jsx", "<ReactMarkdown", "<div dangerouslySetInnerHTML={{__html: x}} /><ReactMarkdown",
     "dangerouslySetInnerHTML"),
    # M3: proxy and app limits drift apart; the two page limits drift apart
    ("PD-03", "deploy/Caddyfile", "max_size 110MB", "max_size 50MB", "below the app"),
    ("PD-03", "deploy/Caddyfile", "max_size 110MB", "max_size 2GB", "far above"),
    ("PD-03", "core/pdf_worker.py", "MAX_PAGES = 1000", "MAX_PAGES = 5000", "must match"),
    ("PD-03", "deploy/docker-compose.yml", "mem_limit: 6g", "mem_limit: 2g", "leaves < 2 GB"),
    # H1/L2: exposure
    ("PD-04", "deploy/docker-compose.yml", '      - "8000"', '      - "8000"\n    ports:\n      - "8000:8000"', "publishes ports"),
    ("PD-04", "run.sh", "--host 127.0.0.1", "--host 0.0.0.0", "--host 127.0.0.1"),
    ("PD-04", "deploy/docker-compose.yml", "KB_DATA_DIR: /data", 'KB_DATA_DIR: /data\n      KB_API_DOCS: "1"', "KB_API_DOCS"),
    ("PD-04", "Dockerfile", '"--proxy-headers", ', "", "--proxy-headers"),
    # Container hardening
    ("PD-05", "deploy/docker-compose.yml", "read_only: true", "read_only: false", "not read_only"),
    ("PD-05", "deploy/docker-compose.yml", "cap_drop: [ALL]", "cap_drop: [NET_RAW]", "cap_drop ALL"),
    ("PD-05", "Dockerfile", "USER app", "USER root", "root"),
    ("PD-05", "deploy/docker-compose.yml", "      - data:/data", "      - data:/data\n      - /var/run/docker.sock:/var/run/docker.sock",
     "docker.sock"),
    ("PD-05", "Dockerfile", "pip install --require-hashes", "pip install", "--require-hashes"),
    # Secrets
    ("PD-06", ".dockerignore", ".env\n", "", "does not exclude .env"),
    ("PD-06", "deploy/bootstrap-vm.sh", "KB_LOGIN_PASSWORD=\n", "KB_LOGIN_PASSWORD=test\n", "pre-fills KB_LOGIN_PASSWORD"),
    # Supply chain
    ("PD-07", "requirements.txt", "numpy==", "numpy>=", "not pinned"),
    ("PD-07", "requirements.txt", "rich==15.0.0", "rich==15.0.1", "regenerate the lock"),
    ("PD-07", "requirements-dev.txt", "pytest==", "rank-bm25==0.2.2\npytest==", "rank-bm25"),
    ("PD-07", "web/package.json", '"react": "19.3.1"', '"react": "^19.3.1"', "not an exact version"),
    # CI/CD
    ("PD-08", ".github/workflows/pipeline.yml", "actions/checkout@11d5960a326750d5838078e36cf38b85af677262", "actions/checkout@v4",
     "not pinned to a commit SHA"),
    ("PD-08", ".github/workflows/pipeline.yml", "        run: python -m pytest -q",
     "        run: echo ${{ github.head_ref }} && python -m pytest -q", "template injection"),
    ("PD-08", ".github/workflows/pipeline.yml", "permissions:\n  contents: read\n\nenv:", "permissions: write-all\n\nenv:", "read-only"),
    ("PD-08", ".github/workflows/pipeline.yml", "  pull_request:\n", "  pull_request_target:\n", "pull_request_target"),
])
def test_check_catches_regression(repo_copy, check_id, rel, old, new, expect):
    repo_copy(rel, old, new)
    problems = run(check_id).problems
    assert any(expect in p for p in problems), problems


def test_pd06_catches_tracked_bytecode(monkeypatch):
    monkeypatch.setattr(audit, "git", lambda *a: "core/__pycache__/x.cpython-311.pyc\nREADME.md\n.env.production\n")
    problems = run("PD-06").problems
    assert any("tracked bytecode" in p for p in problems)
    assert any("looks like a secret: .env.production" in p for p in problems)


def test_pd09_warns_when_storage_code_changed(monkeypatch):
    monkeypatch.setattr(audit, "git", lambda *a: "core/vector_store.py\nREADME.md\n" if a[0] == "diff" else "")
    res = audit.Result()
    CHECKS["PD-09"].fn(res, argparse.Namespace(base="abc123", image=None))
    assert CHECKS["PD-09"].severity == audit.WARN
    assert any("core/vector_store.py changed" in p and "restore_data" in p for p in res.problems)
