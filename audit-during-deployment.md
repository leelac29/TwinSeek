# Security Audit: During-Deployment Findings

**Phase:** Building, installing, configuring and starting the app on a target host
**Codebase:** ProductionRAG hybrid retrieval (CLI + FastAPI server + React UI)
**Audit date:** 2026-12-09 · **Method:** static code review, no exploit was run
**Related:** [audit-pre-deployment.md](audit-pre-deployment.md) · [audit-post-deployment.md](audit-post-deployment.md)

These risks appear while the app is built, installed, configured and started. The code may be fine; the risk is in *how* it is shipped. Finding IDs match across all three files. New IDs here start with `D`.

---

## Summary

| ID | Severity | Finding | Confidence |
|----|----------|---------|------------|
| S2 | High | `run.sh` installs packages on its own at startup, from versions that aren't pinned | Confirmed |
| D1 | High | Exposing the server with `--host 0.0.0.0` (or behind a proxy) with no login or TLS | Confirmed (configuration risk) |
| D2 | Medium | Gemini API key handling: plain `.env`, no key restrictions or separate deploy key | Confirmed |
| S1 | Medium | Unpinned Python install on the target host (build isn't reproducible) | Confirmed |
| D3 | Medium | `npm install` and `vite build` run on the target host | Confirmed |
| M2 | Medium | Permissions on writable state folders (`.index/`, `.cache/`, `.kb/`, `files/`) | Confirmed |
| M4 | Medium | Gemini data-processing terms not chosen at setup | Confirmed (policy risk) |
| D4 | Low | Development settings shipped to production (OpenAPI docs, Vite dev proxy, verbose errors) | Confirmed |
| D5 | Low | Startup makes outbound model "check" calls that cost money and can't be turned off | Confirmed |
| D6 | Low | Running as a normal user with no process limits or sandbox | Confirmed (configuration risk) |

---

## High

### S2. Startup script installs packages on its own
- **Where:**
  - [run.sh:84](run.sh#L84): `pip install -q -r requirements-server.txt` if an import fails.
  - [run.sh:86-87](run.sh#L86-L87): `npm install` when `node_modules/` is missing.
  - [run.sh:89-90](run.sh#L89-L90): `npm run build`.
- **Risk:**
  - Starting the service pulls whatever versions are newest at that moment, so a compromised package release runs at deploy time.
  - `npm install` (unlike `npm ci`) may rewrite the lockfile.
- **Fix:**
  - Split it into separate steps: `build` (in CI) → `artifact` → `run`.
  - The run step must never touch the network for packages.
  - Use `npm ci` and `pip install --require-hashes -r requirements.lock`.

### D1. Exposing the server
- **Where:**
  - [run.sh:96](run.sh#L96) binds to `127.0.0.1`, which is correct.
  - The docstring at [server/app.py:3](server/app.py#L3) shows the uvicorn command, and it's easy to swap in `--host 0.0.0.0` to "share with the team".
- **Risk:** the API has **no login**. Once reachable on a network, anyone there can:
  - read every document,
  - rewrite the model instructions,
  - delete data,
  - spend Gemini credits.
- **Combines with:** M5 (shared conversation) and M6 (no rate limit) in the post-deployment file.
- **Fix:**
  - Never bind to `0.0.0.0` directly.
  - Put a reverse proxy in front (nginx, Caddy, or a cloud load balancer) with TLS and SSO (OIDC or IAP), and keep uvicorn on localhost behind it.
  - Set `--proxy-headers` and `--forwarded-allow-ips` correctly.
- **Verify:** from another machine, `curl http://<host>:8000/api/status` is refused, and the proxy URL asks you to sign in.

---

## Medium

### D2. Gemini API key handling
- **Where:** `.env` loaded at [server/app.py:22](server/app.py#L22) and [main.py:12](main.py#L12). The README tells you to `echo` the key into `.env`, which leaves it in shell history.
- **Risk:**
  - The key sits in plain text, readable by anyone who can read the project folder.
  - Often the same personal key is reused across dev and prod.
  - The key has no API or quota limits set.
- **Fix:**
  - Inject the key from a secrets manager (GCP Secret Manager, Vault) as an environment variable.
  - `chmod 600 .env` if a file has to be used.
  - Use a separate key per environment, limited to the Generative Language API, with a budget alert.
  - Never `echo` keys in the shell.

### S1. Unpinned Python install on the target host
- See [audit-pre-deployment.md](audit-pre-deployment.md#s1-unpinned-python-dependencies).
- **Deploy-time impact:** two deploys of the same commit can install different code.
- **Fix:**
  - Build once in CI into a container image, or a wheelhouse with hashes.
  - Deploy the image digest, not `pip install`.

### D3. Frontend built on the target host
- **Where:** [run.sh:86-91](run.sh#L86-L91).
- **Risk:**
  - npm install scripts (e.g. `fsevents`) and `vite.config.js` run with the service account's permissions on the production machine.
  - Build tools stay installed in production.
- **Fix:**
  - Build `web/dist` in CI with `npm ci`.
  - Ship only the static assets.
  - Don't install Node in the runtime image.

### M2 (deployment side). Permissions on state folders
- **Where:** `.index/`, `.cache/`, `.kb/` and `files/`, all created under the repo folder ([config.py:53-57](config.py#L53-L57), [server/settings.py:10](server/settings.py#L10)).
- **Risk:** M2 (code runs if these files are tampered with) becomes exploitable if these folders are group-writable, on a shared NFS or SMB volume, or restored from an untrusted backup.
- **Fix:**
  - Owner is the service account only (`0700`).
  - Keep them outside the code folder.
  - Never restore an index from a source you don't trust; rebuild it instead.

### M4 (setup side). Gemini data-processing terms
- **Risk:** every passage, question and conversation is sent to Google. A key on the free tier may come with data-use terms that don't fit PHI or PII.
- **Fix, before go-live:**
  - Use a paid or enterprise Google Cloud project with the right data terms (and a BAA if PHI could be present).
  - Record which data classes are allowed in the knowledge base.

---

## Low

### D4. Development settings left on in production
- **OpenAPI docs:** `/api/docs` and `/api/openapi.json` stay on ([server/app.py:50](server/app.py#L50)). See L2.
- **Vite dev proxy:** [web/vite.config.js](web/vite.config.js) is for `npm run dev` only. Make sure production serves the built `dist/`, not the Vite dev server.
- **Verbose errors:** raw exception text (L1).
- **Fix:** add an `APP_ENV=production` switch that turns docs off and makes errors generic.

### D5. Model checks on startup
- **Where:** [server/app.py:46](server/app.py#L46) → [server/kb.py:604](server/kb.py#L604).
- **What happens:** at most once a day, startup sends one `generate_content` call to each listed model.
- **Risk:**
  - Small but uncontrolled cost.
  - Restart loops (crash, then restart) get rate-limited.
  - The app makes outbound calls before any health check passes.
- **Fix:** put this behind an environment variable; skip it when `model_status.json` is fresh or when running in CI.

### D6. Process isolation
- **Risk:** the server runs as whoever started `run.sh`, with full access to their home folder and no memory, CPU or file limits. That makes M3 (PDF bombs) worse.
- **Fix:**
  - Run as a dedicated unprivileged user, or in a container with a read-only root filesystem.
  - Set memory and CPU limits and drop Linux capabilities.
  - Make only the state folders writable.
  - Allow outbound traffic only to `generativelanguage.googleapis.com`.

---

## Deployment-day checklist

- [ ] Image or artifact built in CI from a hash-pinned lock; `run.sh` doesn't install anything at runtime (S2, S1, D3)
- [ ] uvicorn bound to `127.0.0.1` only; reverse proxy with TLS and SSO in front (D1)
- [ ] Gemini key comes from a secrets manager, one per environment, API-restricted, with a budget alert (D2)
- [ ] Data-processing terms and allowed data classes approved (M4)
- [ ] State folders owned by the service account with `0700`, outside the code folder (M2)
- [ ] `APP_ENV=production`: docs off, generic errors, no Vite dev server (D4)
- [ ] Startup model checks turned off or controlled (D5)
- [ ] Dedicated user or container, resource limits, outbound traffic restricted (D6)
- [ ] Smoke test: wrong `Host` gets 400; cross-origin form POST gets 403; unauthenticated request to the proxy gets a sign-in prompt
