#!/usr/bin/env python3
"""TwinSeek pre-deployment security audit.

Runs the checks defined in docs/security/predeploy-audit.md. Each one guards a finding from
audit-pre-deployment.md (H1, M2, S1, ...) so it cannot quietly come back, or a deployment
property the pipeline relies on (container hardening, rollback safety).

    python scripts/predeploy_audit.py                       # repo checks
    python scripts/predeploy_audit.py --image twinseek:ci   # + checks inside the built image
    python scripts/predeploy_audit.py --base <git ref>      # + rollback-safety diff vs last release
    python scripts/predeploy_audit.py --report audit.md --json audit.json

Exit code 1 if any BLOCK check fails. WARN results never fail the run but appear in the report.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional

import yaml

REPO = Path(__file__).resolve().parent.parent
BLOCK, WARN = "block", "warn"
PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"


# --------------------------------------------------------------------------- framework

@dataclass
class Result:
    status: str = PASS
    notes: List[str] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)

    def fail(self, msg: str) -> None:
        self.problems.append(msg)

    def note(self, msg: str) -> None:
        self.notes.append(msg)


@dataclass
class Check:
    id: str
    title: str
    guards: str
    severity: str
    fn: Callable[[Result, argparse.Namespace], None]


CHECKS: List[Check] = []


def check(id_: str, title: str, guards: str, severity: str = BLOCK):
    def wrap(fn):
        CHECKS.append(Check(id_, title, guards, severity, fn))
        return fn
    return wrap


def read(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8")


def const(rel: str, name: str):
    """Value of a module-level constant, evaluated from the AST without importing the module."""
    tree = ast.parse(read(rel))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return _eval(node.value)
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == name:
            return _eval(node.value)
    raise KeyError(f"{name} not found in {rel}")


def _eval(node):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mult, ast.Add, ast.Sub)):
        a, b = _eval(node.left), _eval(node.right)
        return a * b if isinstance(node.op, ast.Mult) else a + b if isinstance(node.op, ast.Add) else a - b
    if isinstance(node, ast.Set):
        return {_eval(e) for e in node.elts}
    if isinstance(node, ast.Tuple):
        return tuple(_eval(e) for e in node.elts)
    if isinstance(node, ast.List):
        return [_eval(e) for e in node.elts]
    if isinstance(node, ast.Dict):
        return {_eval(k): _eval(v) for k, v in zip(node.keys, node.values, strict=True)}
    raise ValueError(f"unsupported constant expression: {ast.dump(node)[:80]}")


def size_bytes(text: str) -> int:
    m = re.fullmatch(r"(\d+)\s*([KMG]i?B?|B)?", text.strip(), re.I)
    if not m:
        raise ValueError(text)
    unit = (m.group(2) or "B").upper().rstrip("B").rstrip("I")
    return int(m.group(1)) * {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3}[unit]


def compose() -> dict:
    return yaml.safe_load(read("deploy/docker-compose.yml"))


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, check=True).stdout


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


# --------------------------------------------------------------------------- checks

@check("PD-01", "Every /api route is behind the API token, the session and the Origin check", "H1, H2, D1")
def api_routes_guarded(r: Result, _args) -> None:
    with tempfile.TemporaryDirectory() as data:
        os.environ.update({"GEMINI_API_KEY": os.environ.get("GEMINI_API_KEY", "audit-not-used"),
                           "KB_MODEL_CHECK": "0", "KB_ALLOWED_HOSTS": "testserver", "KB_DATA_DIR": data})
        os.environ.pop("KB_API_DOCS", None)
        sys.path.insert(0, str(REPO))
        from fastapi.routing import APIRoute
        from fastapi.testclient import TestClient

        import server.app as appmod
        from server import security

        expected_public = {("POST", "/api/login"), ("POST", "/api/logout")}
        if set(security.PUBLIC_ROUTES) != expected_public:
            r.fail(f"PUBLIC_ROUTES changed to {sorted(security.PUBLIC_ROUTES)}; only login/logout may skip the session")

        # No lifespan, so the knowledge base is not started: a request that gets past the guards reaches a
        # handler and fails with 500, which is reported instead of crashing the check.
        client = TestClient(appmod.app, raise_server_exceptions=False)
        token = {"X-KB-Token": security.API_TOKEN}
        routes = [(m, rt.path) for rt in appmod.app.routes if isinstance(rt, APIRoute) for m in sorted(rt.methods - {"HEAD"})]
        api = [(m, p) for m, p in routes if p.startswith("/api/")]
        for method, path in routes:
            if not path.startswith("/api/") and method in security.UNSAFE_METHODS:
                r.fail(f"{method} {path} changes state outside /api, so the token check does not cover it")
        for method, path in api:
            url = re.sub(r"\{[^}]+\}", "audit", path)
            no_token = client.request(method, url)
            if no_token.status_code != 401:
                r.fail(f"{method} {path} without X-KB-Token -> {no_token.status_code}, expected 401")
            foreign = client.request(method, url, headers={**token, "Origin": "https://evil.example"})
            if foreign.status_code != 403:
                r.fail(f"{method} {path} from another Origin -> {foreign.status_code}, expected 403")
            if (method, path) not in expected_public:
                no_session = client.request(method, url, headers=token,
                                            **({"json": {}} if (method, path) in security.JSON_ROUTES else {}))
                if no_session.status_code != 401:
                    r.fail(f"{method} {path} with token but no session -> {no_session.status_code}, expected 401")
        bad_host = client.get("/healthz", headers={"Host": "evil.example"})
        if bad_host.status_code != 400:
            r.fail(f"Unknown Host header -> {bad_host.status_code}, expected 400 (DNS rebinding)")
        r.note(f"{len(api)} API route/method pairs probed")


@check("PD-02", "Browser lockdown: CSP, security headers, and markdown rendering of answers", "M1, L7")
def browser_lockdown(r: Result, _args) -> None:
    csp_src = const("server/security.py", "CSP")
    csp = {}
    for part in csp_src.split(";"):
        bits = part.split()
        if bits:
            csp[bits[0]] = set(bits[1:])
    want = {"default-src": {"'self'"}, "script-src": {"'self'"}, "connect-src": {"'self'"},
            "object-src": {"'none'"}, "base-uri": {"'none'"}, "frame-ancestors": {"'none'"}}
    for d, v in want.items():
        if csp.get(d) != v:
            r.fail(f"CSP {d} is {sorted(csp.get(d, []))}, expected {sorted(v)}")
    if not csp.get("img-src", set()) <= {"'self'", "data:"}:
        r.fail(f"CSP img-src allows {sorted(csp['img-src'])}; remote images re-open exfiltration (M1)")
    if any("unsafe-eval" in s for s in csp.values()):
        r.fail("CSP allows 'unsafe-eval'")

    headers = const("server/security.py", "SECURITY_HEADERS")
    for k, v in {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"}.items():
        if headers.get(k) != v:
            r.fail(f"Security header {k} is {headers.get(k)!r}, expected {v!r}")

    ask = read("web/src/pages/Ask.jsx")
    if not re.search(r"disallowedElements=\{\[\s*'img'\s*\]\}", ask):
        r.fail("Ask.jsx: ReactMarkdown no longer drops <img> (M1 exfiltration channel)")
    if not re.search(r"urlTransform=\{\(url\) => \(/\^#cite-\\d\+\$/\.test\(url\) \? url : ''\)\}", ask):
        r.fail("Ask.jsx: urlTransform no longer limits links to #cite-N anchors (M1 phishing links)")
    for f in sorted((REPO / "web/src").rglob("*.js*")):
        if "dangerouslySetInnerHTML" in f.read_text(encoding="utf-8"):
            r.fail(f"{f.relative_to(REPO)} uses dangerouslySetInnerHTML")
    deps = json.loads(read("web/package.json")).get("dependencies", {})
    for bad in ("rehype-raw", "dompurify", "marked"):
        if bad in deps:
            r.fail(f"web dependency {bad} renders or handles raw HTML; needs a security review")
    if re.search(r"Content-Security-Policy", read("deploy/Caddyfile")):
        r.fail("Caddyfile sets Content-Security-Policy; the app's stricter CSP must be the only one")


@check("PD-03", "Size, page, memory and time limits agree across Caddy, the app and the PDF worker", "M3")
def limits_agree(r: Result, _args) -> None:
    req_cap = const("server/kb.py", "MAX_REQUEST_BYTES")
    m = re.search(r"max_size\s+(\S+)", read("deploy/Caddyfile"))
    if not m:
        r.fail("Caddyfile has no request_body max_size; the proxy would accept unlimited bodies")
    else:
        proxy_cap = size_bytes(m.group(1))
        if proxy_cap < req_cap:
            r.fail(f"Caddy max_size {m.group(1)} is below the app's MAX_REQUEST_BYTES ({req_cap // 2**20} MB): valid uploads fail")
        elif proxy_cap > req_cap * 1.25:
            r.fail(f"Caddy max_size {m.group(1)} is far above MAX_REQUEST_BYTES ({req_cap // 2**20} MB); tighten it")
        else:
            r.note(f"proxy {m.group(1)} >= app {req_cap // 2**20} MB")

    if const("core/document_processor.py", "MAX_PDF_PAGES") != const("core/pdf_worker.py", "MAX_PAGES"):
        r.fail("MAX_PDF_PAGES (document_processor.py) != MAX_PAGES (pdf_worker.py); the code says they must match")

    worker_mem = const("core/pdf_worker.py", "MEMORY_BYTES")
    limit = compose()["services"]["app"].get("mem_limit")
    if not limit:
        r.fail("docker-compose app has no mem_limit; one bad PDF could take the whole VM")
    else:
        lim = size_bytes(str(limit))
        headroom = 2 * 1024 ** 3  # app + index in memory alongside one worker
        if worker_mem + headroom > lim:
            r.fail(f"PDF worker may use {worker_mem // 2**20} MB; container limit {limit} leaves < 2 GB for the app")
        else:
            r.note(f"PDF worker {worker_mem // 2**20} MB within container {limit}")

    cpu, timeout = const("core/pdf_worker.py", "CPU_SECONDS"), const("core/document_processor.py", "PDF_TIMEOUT_SECONDS")
    if not (0 < timeout <= cpu * 2):
        r.fail(f"PDF wall-clock timeout {timeout}s should be > 0 and close to the CPU limit {cpu}s")
    if const("server/kb.py", "MAX_UPLOAD_FILES") > 50:
        r.fail("MAX_UPLOAD_FILES above 50")


@check("PD-04", "Nothing extra is exposed: ports, bind address, API docs, allowed hosts", "H1, L2")
def exposure(r: Result, _args) -> None:
    services = compose()["services"]
    if services["app"].get("ports"):
        r.fail("app publishes ports on the host; only Caddy may (the app has no TLS)")
    for name, svc in services.items():
        for p in svc.get("ports", []) or []:
            host_port = str(p).split(":")[-2] if str(p).count(":") >= 1 else str(p)
            if name != "caddy" or host_port not in ("80", "443"):
                r.fail(f"{name} publishes {p}; only caddy 80/443 are expected")
    env = services["app"].get("environment", {}) or {}
    if str(env.get("KB_API_DOCS", "")) == "1":
        r.fail("KB_API_DOCS=1 in production compose (L2: OpenAPI docs without login)")
    if "*" in str(env.get("KB_ALLOWED_HOSTS", "")):
        r.fail("KB_ALLOWED_HOSTS contains a wildcard (H1: DNS rebinding)")
    if "KB_API_TOKEN" in env:
        r.fail("KB_API_TOKEN is fixed in compose; it must be random per start in production")
    run_sh = read("run.sh")
    hosts = re.findall(r"uvicorn\b[^\n]*--host\s+(\S+)", run_sh)
    if hosts != ["127.0.0.1"]:
        r.fail(f"run.sh must start uvicorn with --host 127.0.0.1 (found {hosts or 'none'})")
    cmd = re.search(r"^CMD\s+(\[[\s\S]*?\])\s*$", read("Dockerfile"), re.M)
    cmd_args = json.loads(re.sub(r"\\\n\s*", "", cmd.group(1))) if cmd else []
    if "--proxy-headers" not in cmd_args:
        r.fail("Dockerfile CMD lacks --proxy-headers: rate limits would see Caddy's IP for every client")
    if 'os.environ.get("KB_API_DOCS") == "1"' not in read("server/app.py"):
        r.fail("server/app.py: API docs are no longer off by default")


@check("PD-05", "Container hardening holds (user, filesystem, capabilities, health check)", "during-deploy audit")
def container_hardening(r: Result, _args) -> None:
    app = compose()["services"]["app"]
    if app.get("read_only") is not True:
        r.fail("app is not read_only")
    if "ALL" not in (app.get("cap_drop") or []):
        r.fail("app does not cap_drop ALL")
    if "no-new-privileges:true" not in (app.get("security_opt") or []):
        r.fail("app lacks no-new-privileges:true")
    if app.get("privileged") or app.get("pid") == "host" or app.get("network_mode") == "host":
        r.fail("app runs privileged or shares the host pid/network namespace")
    for svc_name, svc in compose()["services"].items():
        for v in svc.get("volumes", []) or []:
            src = str(v).split(":")[0]
            if "docker.sock" in src or src in ("/", "/etc", "/root", "/home"):
                r.fail(f"{svc_name} mounts {src} from the host")
    dockerfile = read("Dockerfile")
    users = re.findall(r"^USER\s+(\S+)", dockerfile, re.M)
    if not users or users[-1] in ("root", "0"):
        r.fail("Dockerfile's final USER is root or missing")
    if "--require-hashes" not in dockerfile:
        r.fail("Dockerfile installs Python packages without --require-hashes")
    if re.search(r"^FROM\s+\S+:latest\b|^FROM\s+[^:\s]+\s*(AS|$)", dockerfile, re.M | re.I):
        r.fail("Dockerfile uses an untagged or :latest base image")
    if re.search(r"^ADD\s+https?://", dockerfile, re.M):
        r.fail("Dockerfile ADDs a remote URL (unverified download)")
    hc = re.search(r"HEALTHCHECK[\s\S]*?(/\w+)'", dockerfile)
    if not hc:
        r.fail("Dockerfile has no HEALTHCHECK; deploy and rollback rely on it")
    elif f'@app.get("{hc.group(1)}"' not in read("server/app.py"):
        r.fail(f"HEALTHCHECK calls {hc.group(1)}, which server/app.py does not serve")


@check("PD-06", "Secrets and local state never ship (git, image, bytecode)", "S7, secrets")
def secrets_never_ship(r: Result, _args) -> None:
    gi = read(".gitignore").split()
    for p in (".env", ".kb/", ".index/", ".cache/"):
        if p not in gi:
            r.fail(f".gitignore does not list {p}")
    di = read(".dockerignore").split()
    for p in (".env", ".env.*", ".git", ".kb", ".index", ".cache", "files", "tests"):
        if p not in di:
            r.fail(f".dockerignore does not exclude {p}")
    tracked = git("ls-files").splitlines()
    secretish = re.compile(r"(^|/)(\.env(\..+)?|app\.env|.*\.pem|.*\.key|id_rsa.*|id_ed25519.*|.*\.p12|.*\.pfx|credentials.*\.json)$")
    for f in tracked:
        if secretish.search(f):
            r.fail(f"tracked file looks like a secret: {f}")
        if f.endswith(".pyc") or "/__pycache__/" in f:
            r.fail(f"tracked bytecode (S7): {f}")
    boot = read("deploy/bootstrap-vm.sh")
    for key in ("GEMINI_API_KEY", "KB_LOGIN_USER", "KB_LOGIN_PASSWORD"):
        if not re.search(rf"^{key}=\s*$", boot, re.M):
            r.fail(f"bootstrap-vm.sh app.env template pre-fills {key}")


@check("PD-07", "Dependency pins are exact, locked with hashes, and banned packages stay out", "S1, S3, S4, S5")
def dependency_pins(r: Result, _args) -> None:
    banned = {"sentence-transformers", "rank-bm25", "diskcache", "dill", "torch", "transformers"}

    def pins(rel):
        out = {}
        for raw in read(rel).splitlines():
            line = raw.split("#")[0].strip()
            if not line:
                continue
            m = re.fullmatch(r"([A-Za-z0-9_.\-\[\]]+)==([\w.\-+]+)", line)
            if not m:
                r.fail(f"{rel}: '{line}' is not pinned with ==")
                continue
            out[norm(m.group(1).split("[")[0])] = m.group(2)
        return out

    def locked(rel):
        text = read(rel)
        found = {}
        for m in re.finditer(r"^([A-Za-z0-9_.\-]+)==([\w.\-+]+)[^\n]*\\\n((?:\s+--hash=sha256:[a-f0-9]{64}[^\n]*\n?)+)", text, re.M):
            found[norm(m.group(1))] = m.group(2)
        heads = re.findall(r"^([A-Za-z0-9_.\-]+)==", text, re.M)
        if len(heads) != len(found):
            r.fail(f"{rel}: {len(heads) - len(found)} package(s) without sha256 hashes")
        return found

    runtime_lock = locked("requirements.lock")
    dev_lock = locked("requirements-dev.lock")
    for rel, lock in (("requirements.txt", runtime_lock), ("requirements-server.txt", runtime_lock),
                      ("requirements-dev.txt", dev_lock)):
        for name, ver in pins(rel).items():
            if lock.get(name) != ver:
                r.fail(f"{rel} pins {name}=={ver} but the lock has {lock.get(name)}; regenerate the lock")
    for name in banned & (set(runtime_lock) | set(dev_lock)):
        r.fail(f"banned package {name} is in a lockfile (audit S3/S4/M2)")

    pkg = json.loads(read("web/package.json"))
    for section in ("dependencies", "devDependencies"):
        for name, ver in pkg.get(section, {}).items():
            if not re.fullmatch(r"\d+\.\d+\.\d+", ver):
                r.fail(f"web/package.json {name} is '{ver}', not an exact version")
    lock = json.loads(read("web/package-lock.json")).get("packages", {})
    allowed_scripts = {"fsevents", "esbuild", "@esbuild/darwin-arm64"}
    for path, meta in lock.items():
        if not path:
            continue
        name = path.split("node_modules/")[-1]
        res = meta.get("resolved")
        if res and not res.startswith("https://registry.npmjs.org/"):
            r.fail(f"npm {name} resolves outside registry.npmjs.org: {res}")
        if res and not meta.get("integrity", "").startswith("sha512-"):
            r.fail(f"npm {name} has no sha512 integrity")
        if meta.get("hasInstallScript") and name not in allowed_scripts:
            r.fail(f"npm {name} runs an install script; review it and add it to the allowlist")
    r.note(f"{len(runtime_lock)} runtime + {len(dev_lock)} dev Python packages, {len(lock) - 1} npm packages")


@check("PD-08", "CI/CD supply chain: pinned actions, least privilege, protected deploy path", "S6")
def cicd(r: Result, _args) -> None:
    for wf in sorted((REPO / ".github/workflows").glob("*.y*ml")):
        rel = str(wf.relative_to(REPO))
        text = wf.read_text(encoding="utf-8")
        data = yaml.safe_load(text)
        triggers = data.get(True, data.get("on", {}))  # YAML 1.1 reads `on:` as True
        if isinstance(triggers, dict) and "pull_request_target" in triggers:
            r.fail(f"{rel} uses pull_request_target (runs fork code with secrets)")
        perms = data.get("permissions")
        if perms in ("write-all", None) or (isinstance(perms, dict) and any(v == "write" for v in perms.values())):
            r.fail(f"{rel}: top-level permissions must be read-only (found {perms!r})")
        for m in re.finditer(r"uses:\s*([^\s#]+)", text):
            ref = m.group(1)
            if ref.startswith(("./", "docker://")):
                continue
            if not re.search(r"@[0-9a-f]{40}$", ref):
                r.fail(f"{rel}: {ref} is not pinned to a commit SHA")
        for m in re.finditer(r"run:\s*\|?([\s\S]*?)(?=\n\s*-\s|\n\s{0,6}\w[\w-]*:|\Z)", text):
            if re.search(r"\$\{\{\s*(github\.(actor|head_ref|event\.)|inputs\.)", m.group(1)):
                r.fail(f"{rel}: a run: script expands user-controlled ${{{{ ... }}}} directly (template injection); pass it via env")
                break
        for job_id, job in (data.get("jobs") or {}).items():
            jp = job.get("permissions") or {}
            if jp.get("id-token") == "write":
                env = job.get("environment")
                env_name = env.get("name") if isinstance(env, dict) else env
                if env_name != "production":
                    r.fail(f"{rel}:{job_id} can mint cloud tokens without the protected 'production' environment")
            if "deploy" in job_id and "refs/heads/main" not in str(job.get("if", "")):
                r.fail(f"{rel}:{job_id} can deploy from branches other than main")


@check("PD-09", "Rollback safety: on-disk formats unchanged since the last release", "rollback", WARN)
def rollback_safety(r: Result, args) -> None:
    versions = set(re.findall(r'"version":\s*(\d+)', read("server/kb.py")))
    if len(versions) > 1:
        r.fail(f"server/kb.py writes manifests with different versions {sorted(versions)}")
    if not args.base:
        r.status = SKIP
        r.note("no --base given (first release or local run)")
        return
    try:
        changed = git("diff", "--name-only", f"{args.base}...HEAD").split()
    except subprocess.CalledProcessError:
        r.status = SKIP
        r.note(f"base {args.base} not found in this clone")
        return
    storage = {"core/vector_store.py", "core/bm25_store.py", "core/cache.py", "core/fs.py", "server/settings.py"}
    hits = sorted(storage & set(changed))
    if "server/kb.py" in changed:
        diff = git("diff", f"{args.base}...HEAD", "--", "server/kb.py")
        if re.search(r"^[+-].*(manifest|\"version\"|INDEX_DIR|STATE_DIR|FILES_DIR)", diff, re.M):
            hits.append("server/kb.py (manifest or storage paths)")
    for h in hits:
        r.fail(f"{h} changed since {args.base}: if the stored format changed, roll back with restore_data")
    r.note(f"{len(changed)} files changed since {args.base}")


@check("PD-10", "Built image: non-root, no secrets or test files, UI present, data on /data", "image")
def image_contents(r: Result, args) -> None:
    if not args.image:
        r.status = SKIP
        r.note("no --image given")
        return
    info = json.loads(subprocess.run(["docker", "image", "inspect", args.image], capture_output=True, text=True, check=True).stdout)[0]
    cfg = info["Config"]
    if cfg.get("User") in ("", "root", "0", None):
        r.fail(f"image runs as {cfg.get('User')!r}")
    if "KB_DATA_DIR=/data" not in (cfg.get("Env") or []):
        r.fail("image does not set KB_DATA_DIR=/data")
    if not cfg.get("Healthcheck"):
        r.fail("image has no HEALTHCHECK")
    if set((cfg.get("ExposedPorts") or {}).keys()) != {"8000/tcp"}:
        r.fail(f"image exposes {sorted((cfg.get('ExposedPorts') or {}).keys())}, expected only 8000/tcp")
    script = ("id -u; echo '--app'; ls -A /app; echo '--dist'; ls /app/web/dist/index.html; echo '--bad';"
              " find /app -name '*.pkl' -o -name '*.pickle' -o -name '.env*' -o -name '*.pem' 2>/dev/null")
    out = subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "sh", args.image, "-c", script],
                         capture_output=True, text=True, check=False).stdout
    uid, _, rest = out.partition("--app")
    app_ls, _, rest = rest.partition("--dist")
    dist, _, bad = rest.partition("--bad")
    if uid.strip() == "0":
        r.fail("container process runs as uid 0")
    allowed = {"config.py", "main.py", "core", "rag", "server", "web", "requirements.lock"}
    extra = set(app_ls.split()) - allowed
    if extra:
        r.fail(f"unexpected files in /app: {sorted(extra)}")
    if "index.html" not in dist:
        r.fail("web/dist/index.html missing from the image")
    if bad.strip():
        r.fail(f"forbidden files in /app: {bad.split()}")
    r.note(f"image {args.image}, user {cfg.get('User')}, {info.get('Size', 0) // 2**20} MB")


# --------------------------------------------------------------------------- runner

def run(args) -> int:
    results: Dict[str, Result] = {}
    for c in CHECKS:
        res = Result()
        try:
            c.fn(res, args)
        except Exception as exc:  # noqa: BLE001 - a crashing check is a failed check, reported like one
            res.fail(f"check crashed: {type(exc).__name__}: {exc}")
        if res.status != SKIP:
            res.status = FAIL if res.problems else PASS
        results[c.id] = res

    blocked = [c for c in CHECKS if results[c.id].status == FAIL and c.severity == BLOCK]
    warned = [c for c in CHECKS if results[c.id].status == FAIL and c.severity == WARN]
    icon = {PASS: "✅", SKIP: "⏭️"}
    lines = [
        "# Pre-deployment security audit",
        "",
        f"**Commit:** `{git('rev-parse', '--short', 'HEAD').strip()}` · "
        f"**Run:** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} · "
        f"**Image:** `{args.image or 'not checked'}` · **Base:** `{args.base or 'none'}`",
        "",
        f"**Result: {'BLOCKED' if blocked else 'PASSED'}** — "
        f"{sum(r.status == PASS for r in results.values())} passed, {len(blocked)} blocking, "
        f"{len(warned)} warnings, {sum(r.status == SKIP for r in results.values())} skipped. "
        "Checks are defined in docs/security/predeploy-audit.md.",
        "",
        "| ID | Check | Guards | Level | Result |",
        "|---|---|---|---|---|",
    ]
    for c in CHECKS:
        res = results[c.id]
        mark = icon.get(res.status) or ("❌ FAIL" if c.severity == BLOCK else "⚠️ WARN")
        lines.append(f"| {c.id} | {c.title} | {c.guards} | {c.severity} | {mark} |")
    for c in CHECKS:
        res = results[c.id]
        if res.problems or res.notes:
            lines += ["", f"### {c.id} — {c.title}"]
            lines += [f"- ❌ {p}" if c.severity == BLOCK else f"- ⚠️ {p}" for p in res.problems]
            lines += [f"- {n}" for n in res.notes]
    report = "\n".join(lines) + "\n"
    print(report)
    if args.report:
        Path(args.report).write_text(report, encoding="utf-8")
    if args.json:
        Path(args.json).write_text(json.dumps({
            c.id: {"title": c.title, "guards": c.guards, "severity": c.severity, "status": results[c.id].status,
                   "problems": results[c.id].problems, "notes": results[c.id].notes} for c in CHECKS
        }, indent=2), encoding="utf-8")
    return 1 if blocked else 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--image", help="built image to inspect (PD-10)")
    ap.add_argument("--base", help="git ref of the last release, for the rollback-safety diff (PD-09)")
    ap.add_argument("--report", help="write the Markdown report here")
    ap.add_argument("--json", help="write machine-readable results here")
    ap.add_argument("--only", help="comma-separated check IDs to run")
    args = ap.parse_args(argv)
    if args.only:
        keep = {s.strip().upper() for s in args.only.split(",")}
        CHECKS[:] = [c for c in CHECKS if c.id in keep]
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
