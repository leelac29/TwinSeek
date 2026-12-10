# TwinSeek

**Hybrid-retrieval RAG over your own documents: two searches, one answer.**

TwinSeek answers questions about your PDFs and text files by running two searches side by side — meaning-based
vector search (FAISS) and keyword search (BM25) — fusing them with Reciprocal Rank Fusion, optionally reranking,
and asking Google Gemini to answer with numbered citations back to the source passages.

Use it from the **command line** or the **web app** (React UI + FastAPI server). Both share the same retrieval core.

![Python](https://img.shields.io/badge/python-3.11+-blue) ![FastAPI](https://img.shields.io/badge/FastAPI-server-009688) ![React](https://img.shields.io/badge/React-Vite-61dafb) ![Gemini](https://img.shields.io/badge/LLM-Google%20Gemini-4285f4)

---

## Contents

- [Features](#features)
- [Quick start](#quick-start)
- [Using the CLI](#using-the-cli)
- [Using the web app](#using-the-web-app)
- [Architecture](#architecture)
- [How hybrid search works](#how-hybrid-search-works)
- [Configuration](#configuration)
- [Project structure](#project-structure)
- [Security](#security)
- [Deployment (CI/CD + rollback)](#deployment-cicd--rollback)
- [Development](#development)

---

## Features

**Retrieval**
- **Hybrid search** — FAISS (semantic) + BM25 (keyword), merged with Reciprocal Rank Fusion (RRF)
- **Reranker** — cosine re-scoring of the top hybrid candidates for higher precision; toggle it on or off
- **Compare mode** — see answers with and without the reranker side by side
- **Conversation memory** — keeps the last 6 turns for follow-up questions
- **Answer cache** — SQLite cache (1-hour TTL) skips repeat LLM calls
- **Persistent index** — vectors and metadata saved to `.index/` and reloaded on the next run

**Web app**
- Ask page with streamed answers and clickable `[1]`, `[2]` citations linked to the source passages
- Document library: upload, inspect, replace and remove PDFs and text files; rebuild the index
- Settings page for retrieval options, with a history of changes
- Demo login, audit log, and version history for replaced or removed documents

**Hardened for deployment** — host allowlist, API token + Origin checks, rate limits and a daily cap,
sandboxed PDF parsing, prompt-injection fencing, no pickle files, hash-locked dependencies, and CI with
tests, dependency audits, static analysis and secret scanning. See [Security](#security).

---

## Quick start

**Requirements:** Python 3.11+, Node.js 22+ (for the web app), and a
[Google Gemini API key](https://aistudio.google.com/app/apikey).

```bash
git clone https://github.com/leelac29/TwinSeek.git
cd TwinSeek

# 1. Python environment, installed from the hash-locked file
python3.11 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements.lock

# 2. API key — create .env with an editor (keeps it out of shell history), then lock it down
#    GEMINI_API_KEY=<your_api_key>
chmod 600 .env

# 3. Add documents
cp ~/path/to/*.pdf files/
```

In a shared or hosted deployment, inject `GEMINI_API_KEY` from a secrets manager instead, use a separate key per
environment, restrict it to the Generative Language API, and set a budget alert.

---

## Using the CLI

```bash
.venv/bin/python main.py                    # index files/ and start chatting
.venv/bin/python main.py doc1.pdf doc2.txt  # index specific files
.venv/bin/python main.py --force-reindex    # rebuild the index from scratch
.venv/bin/python main.py --no-reranker      # skip the reranker
.venv/bin/python main.py --compare          # compare reranker on/off for every question
```

**In-chat commands**

| Command | Description |
|---|---|
| `quit` / `exit` | Exit the CLI |
| `clear` | Clear conversation memory |
| `cache` | Show cache stats |
| `compare <question>` | Run a question with and without the reranker |
| `reranker on` / `reranker off` | Toggle the reranker |

---

## Using the web app

Build the UI once, then start the server:

```bash
(cd web && npm ci && npm run build)   # use npm ci, never npm install, so the lockfile doesn't change
./run.sh                              # http://127.0.0.1:8000
```

`run.sh` only starts the app — it never installs packages or builds the UI. Sign in with the demo login
(`test` / `test` by default; change it, see [Security](#security)).

| Page | What it does |
|---|---|
| **Ask** | Ask questions; answers stream in with progress stages and citations |
| **Documents** | Upload, view, replace and remove documents; rebuild the index |
| **Settings** | Retrieval options (reranker, top-k and more), with change history |

To call the API from a script, start the server with a token you choose and send it:

```bash
KB_API_TOKEN="$(openssl rand -hex 24)" ./run.sh      # keep the value
curl -X POST -H "X-KB-Token: $KB_API_TOKEN" http://127.0.0.1:8000/api/reindex
```

For frontend development (`npm run dev`), start both the server and Vite with the same `KB_API_TOKEN`;
the Vite proxy adds it to requests.

---

## Architecture

Two ways in, the command-line chat and the web app, share the same retrieval core.

```mermaid
flowchart TB
    subgraph clients["Ways in"]
        cli["CLI<br/>main.py"]
        ui["Web UI<br/>React + Vite, web/"]
    end

    subgraph server["Web server, server/"]
        guard["Security checks<br/>Host allowlist, API token, Origin,<br/>rate limits + daily cap, CSP headers"]
        api["HTTP API<br/>app.py"]
        kb["Knowledge base service<br/>kb.py"]
        ev["Citations and evidence<br/>evidence.py"]
        audit["Audit log<br/>audit.py"]
    end

    subgraph core["RAG core, core/ and rag/"]
        pipe["RAGPipeline<br/>rag/pipeline.py"]
        proc["Document processor<br/>chunking"]
        pdf["PDF worker<br/>separate process, CPU, memory<br/>and time limits"]
        emb["Embeddings<br/>Gemini embedding model"]
        faiss["FAISS vector store<br/>meaning search"]
        bm25["BM25 store<br/>keyword search"]
        rrf["Hybrid search<br/>reciprocal rank fusion"]
        rr["Reranker<br/>cosine re-score"]
        mem["Conversation memory"]
        cache["Answer cache<br/>SQLite, JSON values"]
    end

    gemini[("Google Gemini API<br/>embeddings + answers")]

    subgraph disk["Local storage"]
        files[("files/<br/>PDF and TXT documents")]
        index[(".index/<br/>vectors.npy + JSON metadata")]
        cachedir[(".cache/<br/>answers.sqlite3")]
        state[(".kb/<br/>settings, audit log,<br/>versions, removed")]
    end

    cli --> pipe
    ui -- "fetch + X-KB-Token header" --> guard --> api
    api --> kb
    api --> audit
    kb --> ev
    pipe --> proc
    kb --> proc
    proc --> pdf
    pdf --> files
    proc --> faiss
    proc --> bm25
    faiss --> emb
    rr --> emb
    emb --> gemini
    pipe --> rrf
    kb --> rrf
    rrf --> faiss
    rrf --> bm25
    pipe --> rr
    kb --> rr
    pipe --> mem
    kb --> mem
    pipe --> cache
    kb --> cache
    pipe -- "generate answer" --> gemini
    kb -- "stream answer" --> gemini
    faiss --- index
    bm25 --- index
    cache --- cachedir
    kb --- state
    audit --- state
```

### How a question is answered

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant UI as Web UI
    participant API as HTTP API + security checks
    participant KB as Knowledge base
    participant Cache as Answer cache
    participant Search as FAISS + BM25
    participant Gemini as Gemini API

    User->>UI: Types a question
    UI->>API: POST /api/ask (JSON, X-KB-Token header)
    API->>API: Check host, origin, token, rate limit, daily cap
    API->>KB: ask(question)
    KB->>Cache: Look up question + settings + index + memory
    alt Cached answer
        Cache-->>KB: Saved answer
    else Not cached
        KB->>Gemini: Embed the question
        KB->>Search: Meaning search (FAISS) and keyword search (BM25)
        Search-->>KB: Two ranked passage lists
        KB->>KB: Merge with reciprocal rank fusion
        opt Reranking on
            KB->>Gemini: Embed candidate passages
            KB->>KB: Re-score by cosine similarity, keep top passages
        end
        KB->>Gemini: Prompt = instructions + fenced passages + recent conversation
        Gemini-->>KB: Answer text, streamed
        KB->>Cache: Save answer as JSON
    end
    KB->>KB: Link citations [1], [2] to passages
    KB-->>UI: Progress stages, answer text, sources (NDJSON stream)
    UI-->>User: Answer with clickable citations (no images or links loaded)
```

### How documents are indexed

```mermaid
flowchart LR
    up["Upload in web UI<br/>or files/ folder for CLI"] --> check["Checks<br/>type, size, file count,<br/>PDF opens in limited process"]
    check --> save["Save to files/<br/>old version kept in .kb/versions"]
    save --> read["Read text<br/>PDF worker or text file"]
    read --> split["Split into passages<br/>sentence-aware, with overlap"]
    split --> embed["Create embeddings<br/>Gemini, in batches"]
    embed --> build["Rebuild FAISS + BM25<br/>keep unchanged documents"]
    build --> write["Write .index/<br/>vectors.npy + JSON, then swap in"]
    write --> clear["Clear answer cache"]
```

---

## How hybrid search works

1. **Dense search** — the question is embedded with Gemini and the top 10 chunks are retrieved from FAISS by cosine similarity.
2. **Sparse search** — BM25 scores chunks by keyword overlap and returns the top 10.
3. **RRF fusion** — the two ranked lists are merged with Reciprocal Rank Fusion:
   `score(d) = Σ 1 / (k + rank(d))`, with `k = 60`.
4. **Rerank** — the fused candidates are re-scored by cosine similarity between question and chunk embeddings,
   and the top 5 go to the LLM inside fenced `<retrieved_context>` tags.

Why both? Vector search finds passages that *mean* the same thing even with different wording; BM25 catches exact
terms — names, codes, acronyms — that embeddings can blur. RRF combines them without having to calibrate their scores.

---

## Configuration

Retrieval and model settings live in `config.py`:

| Parameter | Default | Description |
|---|---|---|
| `embedding_model` | `models/gemini-embedding-001` | Embedding model |
| `embedding_dim` | `3072` | Embedding dimensions |
| `chunk_size` | `512` | Tokens per chunk |
| `chunk_overlap` | `64` | Overlap between chunks |
| `top_k_dense` | `10` | FAISS candidates |
| `top_k_sparse` | `10` | BM25 candidates |
| `top_k_hybrid` | `10` | Candidates after RRF fusion |
| `top_k_final` | `5` | Passages sent to the LLM |
| `rrf_k` | `60` | RRF constant |
| `llm_model` | `gemini-3.8-flash` | Answer model |
| `max_tokens` | `1024` | Max answer length |
| `memory_window` | `6` | Conversation turns kept |
| `cache_ttl` | `3600` | Cache TTL in seconds |

Web server settings are environment variables:

| Variable | Default | Description |
|---|---|---|
| `KB_LOGIN_USER` / `KB_LOGIN_PASSWORD` | `test` / `test` | Demo login |
| `KB_LOGIN_PER_MINUTE` | `10` | Login attempts per client per minute |
| `KB_ALLOWED_HOSTS` | `127.0.0.1,localhost` | Host names the server answers to |
| `KB_API_TOKEN` | random per start | Fixed API token for scripts or the Vite dev server |
| `KB_ASK_PER_MINUTE` | `20` | Questions per client per minute |
| `KB_INDEX_PER_10_MINUTES` | `6` | Uploads and rebuilds per client per 10 minutes |
| `KB_DAILY_REQUEST_CAP` | `1000` | Questions + indexing actions per day, all clients |
| `KB_RETENTION_DAYS` | `30` | Days to keep removed and replaced documents |
| `KB_API_DOCS` | off | Set to `1` to serve OpenAPI docs at `/api/docs` |
| `KB_MODEL_CHECK` | on | Set to `0` to skip the startup model check |
| `KB_DATA_DIR` | project folder | Where `files/`, `.index/`, `.cache/` and `.kb/` live (the Docker image uses `/data`) |

---

## Project structure

```
.
├── main.py                  # CLI entry point
├── config.py                # Retrieval and model settings
├── run.sh                   # Starts the web app on 127.0.0.1
├── Dockerfile               # Production image (UI build + FastAPI)
├── deploy/                  # VM stack: compose, Caddy, deploy/rollback script, bootstrap
├── core/
│   ├── document_processor.py  # PDF/text loading and sentence-aware chunking
│   ├── pdf_worker.py          # Sandboxed PDF parsing (CPU, memory, time limits)
│   ├── embeddings.py          # Gemini embedding wrapper
│   ├── vector_store.py        # FAISS dense store
│   ├── bm25_store.py          # BM25 sparse store
│   ├── hybrid_search.py       # RRF fusion
│   ├── reranker.py            # Cosine reranker + comparison table
│   ├── cache.py               # SQLite answer cache
│   ├── memory.py              # Sliding-window conversation memory
│   └── fs.py                  # Safe file writes
├── rag/
│   └── pipeline.py          # RAGPipeline — orchestrates the CLI flow
├── server/
│   ├── app.py               # FastAPI app and HTTP API
│   ├── kb.py                # Knowledge base service used by the API
│   ├── auth.py              # Demo login and sessions
│   ├── security.py          # Host, token, Origin and rate-limit checks
│   ├── evidence.py          # Citations and evidence
│   ├── settings.py          # Settings and their history
│   └── audit.py             # Audit log
├── web/                     # React + Vite UI (Ask, Documents, Settings, Login)
├── tests/                   # HTTP and storage security tests (pytest)
├── scripts/predeploy_audit.py  # Pre-deployment security audit (PD-01…PD-10)
├── pyproject.toml           # ruff lint rules, incl. banned APIs
├── docs/                    # deployment.md; security/: predeploy-audit.md, journey diagrams
├── audit-*.md               # Security audit findings by deployment phase
├── files/                   # Your PDFs and text files
└── requirements*.txt/.lock  # Pinned and hash-locked dependencies
```

---

## Security

TwinSeek binds to `127.0.0.1` by default. To share it, put a reverse proxy with TLS and single sign-on in front
and add the proxy's host name to `KB_ALLOWED_HOSTS` — don't change the bind address to `0.0.0.0`.

**Demo login.** The web app asks for a username and password, defaulting to `test` / `test` (the server logs a
warning while they do). Set your own before showing it to anyone:

```bash
KB_LOGIN_USER=demo KB_LOGIN_PASSWORD='choose-a-long-password' ./run.sh
```

Sessions last 8 hours and end when the server restarts. This is one shared demo account, not user management:
everyone signed in shares one conversation. Before real users get access, replace it with single sign-on and
per-user conversations.

Built-in protections:
- Requests with an unknown `Host` header get 400 (blocks DNS rebinding).
- Every `/api` request needs the API token in the `X-KB-Token` header and a same-site `Origin` (blocks CSRF
  and cross-site reads). The server puts a new random token into the page it serves on each start.
- Questions and indexing are rate-limited per client, with a daily cap for all clients together.
- Document passages are sent to the model inside `<retrieved_context>` tags with a fixed rule that they are
  data, not instructions, and a passage can't close or fake those tags.
- Uploads: at most 20 files and 100 MB per request, 25 MB and 1,000 pages per file, no repeated names.
- Answers never load images or follow links, so a poisoned document can't send data out through them.
- Index and cache files are JSON and `.npy`, never pickle, so a tampered file can't run code.
- PDFs are parsed in a separate process with CPU, memory and time limits.
- Changes (uploads, removals, rebuilds, settings) are recorded in `.kb/audit.log`; old settings in
  `.kb/settings_history.jsonl`; replaced and removed files are kept in `.kb/versions/` and `.kb/removed/`
  for `KB_RETENTION_DAYS` (default 30).

Indexes built by older versions (`faiss.index`, `*.pkl`) are not loaded. Rebuild them with
`python main.py --force-reindex`, or with **Rebuild** in the web UI.

For the full audit and how each finding was addressed, see
[`docs/security/mermaid_diagram.md`](docs/security/mermaid_diagram.md) and the audit files:
[pre-deployment](audit-pre-deployment.md) · [during deployment](audit-during-deployment.md) ·
[post-deployment](audit-post-deployment.md).

---

## Deployment (CI/CD + rollback)

One GitHub Actions workflow, `.github/workflows/pipeline.yml`, with three jobs:

| Job | When | What |
|---|---|---|
| **`agent_ci`** | every PR, push to `main`, weekly | Lint → tests → security scans → image build + Trivy + smoke test → **pre-deployment security audit**; on `main`, pushes the image to GHCR pinned by digest |
| **`agent_deploy`** | push to `main`, or manual *deploy* | **VM preflight**, then ships the digest to the Azure VM over `az ssh vm` (OIDC, no stored passwords); the VM snapshots data, starts the new release and health-checks it; then a public HTTPS smoke test |
| **`agent_rollback`** | automatically if `agent_deploy` fails, or manual *rollback* | Returns to the previous release (or any earlier digest), optionally restoring the pre-release data snapshot |

On the VM the app runs in Docker behind Caddy (automatic HTTPS), as a non-root user with a read-only
filesystem; all state lives on one volume (`KB_DATA_DIR=/data`). If a new release isn't healthy within
three minutes, the VM rolls itself back before the pipeline even notices.

Manual rollback: **Actions → CI/CD → Run workflow → action: rollback**.
Setup and details: [`docs/deployment.md`](docs/deployment.md). What every release is checked for, and why:
[`docs/security/predeploy-audit.md`](docs/security/predeploy-audit.md).

```bash
docker build -t twinseek .     # build the same image locally
```

---

## Development

**Tests, lint and the pre-deployment audit** (the same gates CI runs):

```bash
.venv/bin/pip install --require-hashes -r requirements-dev.lock
.venv/bin/python -m pytest -q
uvx ruff@0.14.0 check                     # Python: security rules + project banned APIs (pyproject.toml)
(cd web && npm run lint)                  # UI: React + security rules (web/eslint.config.js), Node 22
.venv/bin/python scripts/predeploy_audit.py --image twinseek:ci   # after: docker build -t twinseek:ci .
```

**CI** runs as the `agent_ci` job of `.github/workflows/pipeline.yml` on every pull request, on `main`, and
weekly — see [Deployment](#deployment-cicd--rollback). Dependabot keeps pinned packages, actions and base images
up to date.

**Updating dependencies.** Pins live in `requirements.txt`, `requirements-server.txt` and
`requirements-dev.txt`. After changing one, regenerate the locks and audit them:

```bash
uv pip compile requirements.txt requirements-server.txt --universal --python-version 3.11 --generate-hashes -o requirements.lock
uv pip compile requirements-dev.txt --universal --python-version 3.11 --generate-hashes -o requirements-dev.lock
uvx pip-audit -r requirements.lock --require-hashes --disable-pip
```
