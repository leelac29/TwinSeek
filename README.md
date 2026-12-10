# Production RAG — Hybrid Retrieval with BM25 + FAISS

A production-ready Retrieval-Augmented Generation (RAG) CLI that combines dense vector search (FAISS) and sparse keyword search (BM25) via Reciprocal Rank Fusion, with an optional cross-encoder reranker, conversation memory, and query caching works with the Gemini API.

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

## Features

- **Hybrid Retrieval** — FAISS (semantic) + BM25 (keyword) merged with Reciprocal Rank Fusion (RRF)
- **Reranker** — cosine similarity re-scoring on top hybrid candidates for higher precision
- **Conversation Memory** — retains last 6 turns for multi-turn Q&A
- **Query Cache** — disk-based cache (TTL: 1hr) to skip redundant LLM calls
- **Persistent Index** — FAISS + BM25 indexes saved to `.index/`, reloaded on next run
- **Compare Mode** — side-by-side answers with and without reranker

---

## Project Structure

```
.
├── core/
│   ├── document_processor.py   # PDF/text loading and chunking
│   ├── embeddings.py           # Gemini embedding model wrapper
│   ├── vector_store.py         # FAISS dense store
│   ├── bm25_store.py           # BM25 sparse store
│   ├── hybrid_search.py        # RRF fusion logic
│   ├── reranker.py             # Cosine reranker with comparison table
│   ├── cache.py                # Disk-based query cache
│   └── memory.py               # Sliding window conversation memory
├── rag/
│   └── pipeline.py             # RAGPipeline — orchestrates everything
├── files/                      # Drop your PDFs/TXTs here
├── config.py                   # All hyperparameters in one place
├── main.py                     # CLI entrypoint
└── requirements.txt
```

---

## Setup

**1. Install dependencies**

Install from the lockfile, which pins every package and checks its hash:
```bash
python3.11 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements.lock
```

For the web UI, build it once with `npm ci` (never `npm install`, which can change the lockfile):
```bash
(cd web && npm ci && npm run build)
./run.sh
```
`run.sh` only starts the app. It never installs packages or builds the UI.

**2. Set your Gemini API key**

Put the key in a `.env` file in the project root, using an editor so it doesn't land in your shell history:
```
GEMINI_API_KEY=<your_api_key>
```
Then make the file readable only by you: `chmod 600 .env`. In a shared or hosted deployment, inject
`GEMINI_API_KEY` from a secrets manager instead, use a separate key per environment, restrict it to the
Generative Language API, and set a budget alert.

**3. Add your documents**

Drop PDF or `.txt` files into the `files/` folder.

---

## Usage

```bash
# Auto-ingest from files/ folder and start chat
python main.py

# Ingest specific files
python main.py doc1.pdf doc2.txt

# Force re-index (ignore existing index)
python main.py --force-reindex

# Disable reranker
python main.py --no-reranker

# Auto-compare reranker on/off for every query
python main.py --compare
```

**In-chat commands:**

| Command | Description |
|---|---|
| `quit` / `exit` | Exit the CLI |
| `clear` | Clear conversation memory |
| `cache` | Show cache stats |
| `compare <question>` | Run query with and without reranker |
| `reranker on/off` | Toggle reranker at runtime |

---

## Configuration

All parameters are in `config.py`:

| Parameter | Default | Description |
|---|---|---|
| `embedding_model` | `gemini-embedding-001` | Embedding model |
| `embedding_dim` | `3072` | Embedding dimensions |
| `chunk_size` | `512` | Tokens per chunk |
| `chunk_overlap` | `64` | Overlap between chunks |
| `top_k_dense` | `10` | FAISS candidates |
| `top_k_sparse` | `10` | BM25 candidates |
| `top_k_hybrid` | `10` | After RRF fusion |
| `top_k_final` | `5` | After reranker |
| `rrf_k` | `60` | RRF constant |
| `llm_model` | `gemini-2.0-flash` | LLM for generation |
| `memory_window` | `6` | Conversation turns kept |
| `cache_ttl` | `3600` | Cache TTL in seconds |

---

## How Hybrid Search Works

1. **Dense search** — query is embedded via Gemini and top-10 chunks are retrieved from FAISS by cosine similarity.
2. **Sparse search** — BM25 scores chunks by keyword overlap and returns top-10.
3. **RRF fusion** — both ranked lists are merged using Reciprocal Rank Fusion:  
   `score(d) = Σ 1 / (k + rank(d))` where `k=60`
4. **Reranker** — top hybrid results are re-scored by cosine similarity between query and chunk embeddings, then the final top-5 are passed to the LLM.

---

## Security

The web API has **no login**. Keep it bound to `127.0.0.1` (as `run.sh` does). To share it, put a
reverse proxy with TLS and single sign-on in front, and add the proxy's host name to `KB_ALLOWED_HOSTS`.
Until conversations are separated per user, use it as a single-user tool: everyone who can reach it
shares one conversation.

**Demo login.** The web app asks for a username and password. For demos they default to `test` / `test`
(the server logs a warning while they do). Set your own before showing it to anyone:
```bash
KB_LOGIN_USER=demo KB_LOGIN_PASSWORD='choose-a-long-password' ./run.sh
```
Sessions last 8 hours and end when the server restarts. This is one shared demo account, not user
management: before real users get access, replace it with single sign-on and per-user conversations.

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

Server settings (environment variables): `KB_LOGIN_USER`, `KB_LOGIN_PASSWORD`, `KB_LOGIN_PER_MINUTE`,
`KB_ALLOWED_HOSTS`, `KB_API_TOKEN`, `KB_API_DOCS=1` (OpenAPI
docs, off by default), `KB_MODEL_CHECK=0` (skip the startup model check), `KB_ASK_PER_MINUTE`,
`KB_INDEX_PER_10_MINUTES`, `KB_DAILY_REQUEST_CAP`, `KB_RETENTION_DAYS`. See the top of `server/app.py`.

To call the API from a script, start the server with a token you choose and send it:
```bash
KB_API_TOKEN="$(openssl rand -hex 24)" ./run.sh      # keep the value
curl -X POST -H "X-KB-Token: $KB_API_TOKEN" http://127.0.0.1:8000/api/reindex
```
For `npm run dev`, start both the server and Vite with the same `KB_API_TOKEN`; the Vite proxy adds it.

Indexes built by older versions (`faiss.index`, `*.pkl`) are not loaded. Rebuild them with
`python main.py --force-reindex`, or with Rebuild in the web UI.

### Updating dependencies

Pins live in `requirements.txt`, `requirements-server.txt` and `requirements-dev.txt`. After changing one,
regenerate the locks and audit them:
```bash
uv pip compile requirements.txt requirements-server.txt --universal --python-version 3.11 --generate-hashes -o requirements.lock
uv pip compile requirements-dev.txt --universal --python-version 3.11 --generate-hashes -o requirements-dev.lock
uvx pip-audit -r requirements.lock --require-hashes --disable-pip
```

---

## Requirements

- Python 3.11+
- Google Gemini API key ([get one here](https://aistudio.google.com/app/apikey))
