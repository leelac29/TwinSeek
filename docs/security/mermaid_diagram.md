# Security journey and current architecture

Finding IDs (H1, M2, S1 and so on) match the audit files:
[pre-deployment](../../audit-pre-deployment.md) ·
[during deployment](../../audit-during-deployment.md) ·
[post-deployment](../../audit-post-deployment.md).

Colours: red marks a problem found along the way, yellow marks something still open,
and dashed boxes are planned layers that don't exist yet.

## 1. The journey: every phase and change

```mermaid
flowchart TD
    A["START: existing project<br/>CLI RAG: BM25 + FAISS + RRF fusion<br/>Gemini embeddings and answers<br/>rerank, memory, query cache<br/>plus FastAPI + React web UI<br/>code from an external personal repo"]
    A --> B["SECURITY AUDIT<br/>static review of code, deps, repo<br/>no exploit run"]

    subgraph FINDINGS["Findings"]
        direction LR
        H["High<br/>H1 no Host check, DNS rebinding<br/>H2 CSRF on state-changing routes<br/>S2 run.sh installs packages at start<br/>D1 no login if exposed"]
        M["Medium<br/>M1 markdown images leak data<br/>M2 pickle in index and cache<br/>M3 upload and PDF exhaustion<br/>M5 one shared conversation<br/>M6 no rate limit<br/>S1 unpinned deps"]
        L["Low<br/>L1 raw errors shown, L2 docs open<br/>L3 manifest paths trusted<br/>L4 silent overwrites, L5 no retention<br/>L6 stale CLI cache, L7 no headers<br/>L8 md5 chunk ids, S3 unused torch<br/>S4 unmaintained rank-bm25, S7 .pyc"]
    end
    B --> FINDINGS
    FINDINGS --> C["3 CHECKLISTS<br/>pre-deployment<br/>during deployment<br/>post-deployment"]

    C --> P1
    subgraph FIX["FIXES IN CODE, in phases (branch security-fixes)"]
        direction TB
        P1["Phase 1: HTTP layer<br/>Host allowlist, TrustedHostMiddleware<br/>per-start API token in the page, on every /api call<br/>same-site Origin on reads and changes<br/>JSON content type on JSON routes<br/>rate limits + daily cap, Retry-After<br/>CSP, nosniff, no-referrer, DENY framing<br/>API docs off unless KB_API_DOCS=1"]
        P2["Phase 2: storage<br/>pickle removed everywhere<br/>vectors.npy, allow_pickle off + JSON metadata<br/>diskcache replaced by SQLite with JSON<br/>BM25 rebuilt from text on load<br/>old pickle index detected, never loaded<br/>state folders 0700, sha256 chunk ids"]
        P3["Phase 3: prompt, UI and errors<br/>passages fenced in retrieved_context tags<br/>fixed rule: passages are data, not instructions<br/>images never loaded, URLs blanked<br/>links shown as plain text<br/>unknown errors logged with a reference<br/>CLI cache keyed on index + memory"]
        P4["Phase 4: uploads and files<br/>Content-Length cap, 100 MB per request<br/>20 files, 25 MB each, read up to cap<br/>1000-page limit, no repeated names<br/>PDFs parsed in a child process<br/>CPU, memory and 120 s limits<br/>paths kept inside files/<br/>replaced files kept in .kb/versions"]
        P5["Phase 5: supply chain<br/>exact pins + hash-locked requirements.lock<br/>sentence-transformers, rank-bm25,<br/>diskcache removed; BM25 in repo<br/>run.sh never installs or builds<br/>npm ci, .pyc untracked<br/>CI: tests, pip-audit, npm audit,<br/>bandit, semgrep, gitleaks + Dependabot"]
        P6["Phase 6: operations<br/>audit log .kb/audit.log<br/>settings history file<br/>30-day retention for removed files<br/>/healthz endpoint<br/>KB_MODEL_CHECK=0 switch<br/>warning if .env is readable by others"]
        P1 --> P2 --> P3 --> P4 --> P5 --> P6
    end

    P6 --> CMP["COMPARED with a second hardened copy<br/>Paritosh17/rag<br/>adopted: token, daily cap, prompt fence,<br/>page limit, duplicate names, urlTransform<br/>kept ours where stricter: no legacy pickle<br/>or faiss.read_index, no diskcache,<br/>PDF parsing in a child process"]
    CMP --> NODE["PROBLEM: local Node is v16<br/>vite build and Playwright MCP failed<br/>used Node 22 explicitly"]:::bad
    NODE --> V1["VALIDATION<br/>42 tests: HTTP, storage, PDFs, paths,<br/>uploads, prompt fence<br/>pip-audit: no known vulnerabilities<br/>npm audit: 0 vulnerabilities<br/>bandit: no medium or high findings<br/>live smoke test on 127.0.0.1"]
    V1 --> GAP["NOT YET VERIFIED<br/>no real Gemini call (placeholder key)<br/>web UI not checked in a browser<br/>Mermaid not rendered locally"]:::warn
    V1 --> DOCS["DOCS<br/>README: security section<br/>Mermaid architecture diagrams<br/>this file"]

    DOCS --> OPEN["STILL OPEN<br/>M5 per-user conversations need SSO<br/>D1 proxy with TLS + SSO, not built<br/>D2 / P5 secrets manager, key rotation<br/>D6 container and resource limits<br/>M4 Gemini data-processing approval<br/>P4 alerts, S6 branch protection<br/>pin CI actions to commit hashes<br/>nothing committed to git yet"]:::warn
    GAP --> OPEN

    classDef bad fill:#fde2e2,stroke:#c0392b,color:#000
    classDef warn fill:#fff3cd,stroke:#b8860b,color:#000
```

## 2. Current architecture, with the layer each change added

```mermaid
flowchart LR
    U["Browser<br/>React UI, built with npm ci"] -->|"fetch + X-KB-Token<br/>same-site Origin"| BIND["uvicorn bound to 127.0.0.1<br/>run.sh, no installs"]
    CLI["CLI<br/>main.py"] --> RAG

    subgraph PLANNED["Planned before sharing, not built"]
        direction TB
        PX["Reverse proxy<br/>TLS + single sign-on"]
        SM["Secrets manager<br/>key per environment"]
        MON["Monitoring and alerts<br/>401, 402, 429, disk growth"]
    end
    PX -.-> BIND

    subgraph HOST["Local machine"]
        direction TB
        BIND --> TH["TrustedHostMiddleware<br/>H1: unknown Host gets 400"]
        TH --> SEC["Security middleware<br/>H2: API token 401, Origin 403<br/>JSON only, 415<br/>M6: rate limits + daily cap, 429<br/>L7: CSP and headers"]
        SEC --> APP["FastAPI routes<br/>L2: docs off<br/>M3: upload caps<br/>/healthz"]
        APP --> AUD["Audit log<br/>P1: who did what"]
        APP --> KB["Knowledge base service<br/>L1: generic errors<br/>L3: paths inside files/<br/>L4: keep old versions"]
        KB --> RAG["RAG core<br/>BM25 in repo + FAISS + RRF + rerank<br/>M1: passages fenced as data"]
        KB --> PW["PDF worker process<br/>M3: CPU, memory, time limits"]
        RAG --> DATA[("M2: no pickle<br/>.index/ vectors.npy + JSON<br/>.cache/ SQLite, JSON values<br/>.kb/ settings, history, audit<br/>folders 0700")]
        PW --> FILES[("files/<br/>PDF and TXT")]
        KEY["Gemini key in .env<br/>chmod 600 advised"]:::warn
        KB -.-> KEY
        CONVO["One shared conversation<br/>M5: single user only"]:::warn
        KB --- CONVO
    end

    RAG -->|"questions, passages,<br/>recent conversation"| GEM["Google Gemini API<br/>M4: data leaves your organization"]:::warn
    SM -.-> KEY
    MON -.-> APP
    CI["GitHub CI + Dependabot<br/>S6 / P2: weekly audits"] -.-> HOST

    classDef warn fill:#fff3cd,stroke:#b8860b,color:#000
    classDef planned fill:#eef2ff,stroke:#6366f1,stroke-dasharray:5 5,color:#000
    class PX,SM,MON planned
```
