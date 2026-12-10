# Pre-deployment security audit

**What it is:** the gate every TwinSeek release passes before it can reach the VM. It turns the findings in
[`audit-pre-deployment.md`](../../audit-pre-deployment.md) (and the deployment design in
[`docs/deployment.md`](../deployment.md)) into checks that run on every pull request and every push to `main`,
so a fixed finding can't quietly come back.

**Where it runs:** in `agent_ci` ([`.github/workflows/pipeline.yml`](../../.github/workflows/pipeline.yml)), in five gates.
A failure in any gate stops the release: no image is published and `agent_deploy` never starts.

```mermaid
flowchart LR
    L["1 · Lint<br/>ruff · ESLint · hadolint<br/>shellcheck · actionlint · zizmor<br/>compose + Caddyfile"] --> T["2 · Tests<br/>pytest"]
    T --> S["3 · Scans<br/>pip-audit · bandit · npm audit<br/>Semgrep · gitleaks"]
    S --> I["4 · Image<br/>build · Trivy · smoke test"]
    I --> A["5 · Audit<br/>PD-01 … PD-10"]
    A --> P(["publish digest"]) --> V["VM preflight<br/>(agent_deploy)"] --> D(["deploy"])
```

The report from gate 5 appears in the run summary and is kept for 90 days as the `predeploy-audit` artifact.

Run it locally:

```bash
.venv/bin/python scripts/predeploy_audit.py                          # repo checks
docker build -t twinseek:ci . && \
  .venv/bin/python scripts/predeploy_audit.py --image twinseek:ci    # + image checks
.venv/bin/python scripts/predeploy_audit.py --base origin/main       # + rollback-safety diff
```

**Levels:** `block` fails the release; `warn` is reported but doesn't fail it.
[`tests/test_predeploy_audit.py`](../../tests/test_predeploy_audit.py) breaks the project in 26 specific
ways and proves the matching check catches each one, so a check can't silently become a no-op.

---

## Gate 5: audit checks

| ID | Level | Check | Guards |
|---|---|---|---|
| PD-01 | block | Every `/api` route rejects requests with no token, no session, or a foreign Origin | H1, H2, D1 |
| PD-02 | block | Browser lockdown: CSP, security headers, markdown rendering of answers | M1, L7 |
| PD-03 | block | Limits agree across Caddy, the app and the PDF worker | M3 |
| PD-04 | block | Nothing extra is exposed | H1, L2 |
| PD-05 | block | Container hardening | during-deploy |
| PD-06 | block | Secrets and local state never ship | S7 |
| PD-07 | block | Dependency pins exact, locked with hashes, banned packages absent | S1, S3, S4, S5 |
| PD-08 | block | CI/CD supply chain | S6 |
| PD-09 | warn | Rollback safety: storage format unchanged since the last release | rollback |
| PD-10 | block | Built image contents | image |

### PD-01 · API route coverage (H1, H2, D1)
Loads the FastAPI app, **lists every registered route**, and calls each `/api` route and method three
ways. Each call must be refused:
- with no `X-KB-Token` → 401;
- from another site's Origin → 403;
- with the token but no session → 401. Only `POST /api/login` and `/api/logout` are exempt.

It also checks that:
- `PUBLIC_ROUTES` is exactly that pair;
- no route outside `/api` changes state, since only `/api` gets the token check;
- an unknown `Host` header gets 400.

*Why it isn't just a test:* the tests cover the routes that existed when they were written. This
check covers the routes that exist **now**, so a new route can't ship without auth.

### PD-02 · Browser lockdown (M1, L7)
- **CSP** in `server/security.py`:
  - `default-src`, `script-src` and `connect-src` are `'self'`;
  - `img-src` is only `'self' data:`, because remote images were the exfiltration channel;
  - `object-src` and `base-uri` are `'none'`, `frame-ancestors` is `'none'`, and there's no `unsafe-eval`.
- **Headers:** `nosniff`, `no-referrer` and `X-Frame-Options: DENY`.
- **Ask.jsx:** `ReactMarkdown` keeps `disallowedElements={['img']}` and a `urlTransform` that only allows
  `#cite-N` anchors.
- **No raw HTML:** no `dangerouslySetInnerHTML` anywhere, and no `rehype-raw`, `marked` or `dompurify` in the
  dependencies without a review.
- The Caddyfile must not set its own CSP, which would override the app's.

### PD-03 · Limits agree across layers (M3)
- Caddy's `request_body max_size` must be ≥ `MAX_REQUEST_BYTES`, or valid uploads fail. It must also be ≤ 125% of
  it, or the proxy buffers huge bodies the app will reject anyway.
- `MAX_PDF_PAGES` (document_processor) must equal `MAX_PAGES` (pdf_worker). The code says they must match, and
  until now nothing enforced it.
- The PDF worker's memory cap plus 2 GB of headroom must fit under the container's `mem_limit`.
- The PDF wall-clock timeout must be close to the worker's CPU limit, and the upload file-count cap must stay ≤ 50.

### PD-04 · Exposure (H1, L2)
- The app publishes no host ports. Only Caddy publishes 80 and 443.
- `KB_API_DOCS` isn't `1`, `KB_ALLOWED_HOSTS` has no wildcard, and `KB_API_TOKEN` isn't fixed in the
  production compose file.
- `run.sh` starts uvicorn with exactly `--host 127.0.0.1`.
- The Dockerfile `CMD` includes `--proxy-headers`. Without it, every client looks like Caddy, which breaks the
  per-client rate limits.
- `server/app.py` still keeps the API docs off by default.

### PD-05 · Container hardening
- **Compose:**
  - the app is `read_only`, with `cap_drop: ALL` and `no-new-privileges`;
  - it isn't privileged and shares no host network or PID namespace;
  - no service mounts `docker.sock`, `/`, `/etc`, `/root` or `/home`.
- **Dockerfile:**
  - the final `USER` isn't root, and pip installs use `--require-hashes`;
  - base images aren't `:latest` or untagged, and there's no `ADD` of a remote URL;
  - the `HEALTHCHECK` path is a route the app actually serves. Deploy and rollback depend on it.

### PD-06 · Secrets never ship (S7)
- `.gitignore` covers `.env`, `.kb/`, `.index/` and `.cache/`.
- `.dockerignore` excludes `.env*`, `.git`, `.kb`, `.index`, `.cache`, `files` and `tests`.
- No tracked file looks like a secret: `.env*`, `app.env`, `*.pem`, `*.key`, `id_rsa*`, `*.p12` or
  `credentials*.json`.
- No `.pyc` or `__pycache__` files are tracked.
- The `app.env` template in `bootstrap-vm.sh` leaves every secret empty.

### PD-07 · Dependencies (S1, S3, S4, S5)
- **Python:**
  - every line in `requirements*.txt` is pinned with `==`;
  - each pin appears in the matching `.lock` at the **same version** with sha256 hashes, which catches
    "edited the pin, forgot to regenerate the lock";
  - banned packages aren't in any lock: `sentence-transformers`, `torch`, `transformers`, `rank-bm25`,
    `diskcache` and `dill`.
- **npm:**
  - `package.json` versions are exact;
  - every lockfile entry resolves from `registry.npmjs.org` with a sha512 integrity hash;
  - no package runs an install script unless it's on a reviewed allowlist (`fsevents`, `esbuild`).

### PD-08 · CI/CD supply chain (S6)
For every workflow:
- No `pull_request_target`.
- Top-level `permissions` are read-only.
- Every `uses:` is pinned to a 40-character commit SHA. Dependabot updates them.
- No `run:` script expands `github.head_ref`, `github.actor`, `github.event.*` or `inputs.*` directly. Those go
  through `env:` to prevent template injection.
- Any job that can mint cloud tokens (`id-token: write`) runs in the protected `production` environment.
- Deploy jobs only run from `main`.

### PD-09 · Rollback safety (warn)
With `--base` (CI passes the previous `main` commit, or the PR base), it lists changes since the last release to
code that defines what's stored on disk:
- `core/vector_store.py`, `core/bm25_store.py`, `core/cache.py`, `core/fs.py` and `server/settings.py`;
- manifest or storage-path lines in `server/kb.py`.

If any changed, the release can still go out, but the warning says a rollback may need **`restore_data`**,
because the older release may not read data the new one wrote. It also fails if `server/kb.py` writes manifests
with different `version` numbers.

### PD-10 · Built image (with `--image`)
- The image user isn't root, and the process doesn't run as uid 0.
- `KB_DATA_DIR=/data` is set.
- It has a `HEALTHCHECK`, and only `8000/tcp` is exposed.
- `/app` holds only the runtime files (`config.py`, `main.py`, `core`, `rag`, `server`, `web`, `requirements.lock`).
- `web/dist/index.html` is present.
- No `*.pkl`, `*.pickle`, `.env*` or `*.pem` files are anywhere under `/app`.

---

## Gate 1: lint (project-specific rules)

### Python: ruff (`pyproject.toml`)
Rules for correctness and security (bugbear, bandit, blind-except, async, logging, pylint errors, ruff), plus
these **banned APIs**, each with the reason shown in the error:

| Banned | Why |
|---|---|
| `pickle`, `marshal`, `shelve`, `dill`, `diskcache` | M2: index and cache files that run code when loaded |
| `faiss.read_index`, `faiss.write_index`, `numpy.load` | M2: only `core/vector_store.py` loads vectors, with `allow_pickle=False` |
| `fastapi.middleware.cors`, `starlette.middleware.cors` | H2: the API is same-origin only |
| `pypdf` (except `core/pdf_worker.py`) | M3: PDFs are parsed only in the resource-limited child process |
| `sentence_transformers`, `rank_bm25` | S3/S4: removed dependencies must not come back |
| `random`, `os.system`, `os.popen`, `tempfile.mktemp` | weak tokens, shell injection, race-prone temp files |

Every exception in the code is a `# noqa: <rule> - <reason>` on that line, never a file-wide switch.

### Web UI: ESLint (`web/eslint.config.js`)
React and hooks rules, plus:

| Rule | Why |
|---|---|
| No `dangerouslySetInnerHTML` or `innerHTML`/`outerHTML` assignment | XSS; bypasses markdown sanitising (M1) |
| Every `<ReactMarkdown>` sets `disallowedElements` and `urlTransform`; no `rehypePlugins` or `skipHtml` | M1: image exfiltration and phishing links from model output |
| `fetch` and `XMLHttpRequest` only in `src/api.js` | H1/H2: every call must send `X-KB-Token`, and 401 handling lives in one place |
| No `localStorage`, `sessionStorage` or `document.cookie` | the token and answers must not outlive the page; the session cookie is HttpOnly |
| No `window.open`, `eval`, `new Function` or `javascript:` URLs | phishing and code injection |

### Infrastructure
| Tool | Checks |
|---|---|
| hadolint | Dockerfile best practice |
| shellcheck (warning level) | `deploy/twinseek.sh`, `deploy/bootstrap-vm.sh` |
| actionlint | workflow syntax, expressions, embedded shell |
| zizmor | workflow security: template injection, unpinned actions, cache poisoning, credential persistence, excessive permissions |
| `docker compose config` | the production compose file is valid |
| `caddy validate` | the Caddyfile is valid |

---

## VM preflight (`agent_deploy`, before the live app is touched)

`twinseek.sh preflight` covers what only the VM can answer. `deploy` also runs it itself, so a manual deploy
is gated too. Any ❌ stops the release with the current one still serving.

| Check | Why |
|---|---|
| `app.env` is `root:600` | it holds the Gemini key and login |
| `GEMINI_API_KEY` is set | the app won't start without it |
| `KB_LOGIN_USER`/`KB_LOGIN_PASSWORD` aren't the `test`/`test` demo default; the password has ≥ 12 characters and differs from the user name | `server/auth.py` falls back to `test`/`test` when they're unset |
| `KB_API_DOCS` isn't `1`; `KB_API_TOKEN` isn't fixed (warning) | L2; a fixed token never rotates |
| `TWINSEEK_DOMAIN` is a host name that resolves to this VM's public IP, taken from the Azure metadata service | Let's Encrypt fails otherwise, and HTTPS breaks |
| The clock is NTP-synchronised | TLS and certificate issuance fail on a skewed clock |
| Docker is running; ≥ 5 GB free; RAM above the container limit (warning) | room for the new image plus a data snapshot |
| Ports 80/443 are free or held by Caddy | another service would hijack or block the domain |

`app.env` is read with `grep`, never `source`d, so a tampered file can't run code during preflight.
