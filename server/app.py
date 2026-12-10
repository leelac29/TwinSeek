"""HTTP API and web UI for the knowledge base.

Run with ./run.sh, or:  .venv/bin/python -m uvicorn server.app:app --host 127.0.0.1 --port 8000

Keep it bound to 127.0.0.1. The API has no login: to share it, put a reverse proxy
with TLS and single sign-on in front, and add its host name to KB_ALLOWED_HOSTS.

Environment:
  KB_ALLOWED_HOSTS          host names to answer to (default: 127.0.0.1,localhost)
  KB_LOGIN_USER             demo login username (default: test)
  KB_LOGIN_PASSWORD         demo login password (default: test)
  KB_LOGIN_PER_MINUTE       login attempts per client per minute (default 10)
  KB_API_TOKEN              fixed API token for scripts or the Vite dev server (default: random per start)
  KB_DAILY_REQUEST_CAP      questions + indexing actions per day, all clients together (default 1000)
  KB_API_DOCS=1             serve the OpenAPI docs at /api/docs (off by default)
  KB_MODEL_CHECK=0          skip the daily test call to each answer model at startup
  KB_ASK_PER_MINUTE         questions per client per minute (default 20)
  KB_INDEX_PER_10_MINUTES   uploads and rebuilds per client per 10 minutes (default 6)
  KB_RETENTION_DAYS         days to keep removed and replaced documents (default 30)
"""
from __future__ import annotations

import os

os.environ.setdefault("OMP_NUM_THREADS", "1")  # same as main.py: FAISS and OpenMP on macOS
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

import json
import logging
import stat
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

REPO = Path(__file__).resolve().parent.parent
load_dotenv(REPO / ".env")
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

if not os.environ.get("GEMINI_API_KEY"):
    raise SystemExit("GEMINI_API_KEY is not set. Add it to the .env file next to main.py.")

log = logging.getLogger("kb")
try:
    if (REPO / ".env").stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        log.warning("The .env file holding the Gemini API key can be read by other users. Run: chmod 600 .env")
except OSError:
    pass

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.datastructures import UploadFile

from server import audit, auth
from server.kb import MAX_REQUEST_BYTES, MAX_UPLOAD_BYTES, MAX_UPLOAD_FILES, Busy, KnowledgeBase, NotFound
from server.security import API_TOKEN, allowed_hosts, make_middleware
from server.settings import SettingsError

if auth.using_default_credentials():
    log.warning("Demo login is test / test. Set KB_LOGIN_USER and KB_LOGIN_PASSWORD before showing this to anyone.")

WEB_DIST = REPO / "web" / "dist"

kb: Optional[KnowledgeBase] = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global kb
    kb = KnowledgeBase()
    if os.environ.get("KB_MODEL_CHECK", "1") != "0":
        threading.Thread(target=kb.check_models, daemon=True).start()
    yield


DOCS_ENABLED = os.environ.get("KB_API_DOCS") == "1"
app = FastAPI(
    title="Knowledge base", lifespan=lifespan,
    docs_url="/api/docs" if DOCS_ENABLED else None,
    openapi_url="/api/openapi.json" if DOCS_ENABLED else None,
    redoc_url=None,
)
# Middleware added last runs first: the Host check runs before everything else.
app.middleware("http")(make_middleware(DOCS_ENABLED))
app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts())


def _kb() -> KnowledgeBase:
    if kb is None:  # not an assert: python -O would strip it
        raise RuntimeError("Knowledge base is not started")
    return kb


def _error(status: int, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"message": message, **extra})


class AskBody(BaseModel):
    question: str
    rerank: Optional[bool] = None


class LoginBody(BaseModel):
    username: str
    password: str


class EstimateBody(BaseModel):
    chunk_size: int
    chunk_overlap: int


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"ok": kb is not None}


@app.post("/api/login")
def login(body: LoginBody, request: Request):
    if len(body.username) > 200 or len(body.password) > 200 or not auth.check_password(body.username, body.password):
        audit.record(request, "auth.login_failed", body.username[:200])
        raise _error(401, "That username and password don't match.")
    sid = auth.SESSIONS.create(body.username)
    request.state.user = body.username
    audit.record(request, "auth.login", body.username)
    response = JSONResponse({"user": body.username})
    auth.set_session_cookie(response, request, sid)
    return response


@app.post("/api/logout")
def logout(request: Request):
    user = auth.current_user(request)
    auth.SESSIONS.end(request.cookies.get(auth.COOKIE))
    if user:
        audit.record(request, "auth.logout", user)
    response = JSONResponse({"user": None})
    auth.clear_session_cookie(response, request)
    return response


@app.get("/api/me")
def me(request: Request):
    return {"user": request.state.user}


@app.get("/api/status")
def status():
    return _kb().status()


@app.get("/api/conversation")
def conversation():
    return _kb().conversation()


@app.post("/api/conversation/reset")
def reset_conversation(request: Request):
    audit.record(request, "conversation.reset")
    return _kb().reset_conversation()


@app.post("/api/ask")
def ask(body: AskBody):
    if len(body.question) > 4000:
        raise _error(422, "Keep questions under 4,000 characters.")

    def lines():
        for event in _kb().ask(body.question, body.rerank):
            yield json.dumps(event) + "\n"

    return StreamingResponse(lines(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


@app.get("/api/suggestions")
def suggestions():
    return _kb().suggestions()


@app.get("/api/documents")
def documents():
    return _kb().documents()


@app.post("/api/documents")
async def upload(request: Request):
    # Check the declared size before reading anything, then read each file only up to its cap.
    try:
        length = int(request.headers.get("content-length", ""))
    except ValueError:
        raise _error(411, "Send the upload with a Content-Length header.") from None
    if length > MAX_REQUEST_BYTES:
        raise _error(413, f"Upload at most {MAX_REQUEST_BYTES // (1024 * 1024)} MB at a time.")
    try:
        form = await request.form(max_files=MAX_UPLOAD_FILES, max_fields=MAX_UPLOAD_FILES)
    except Exception:  # noqa: BLE001 - any multipart parse failure is the client's fault
        raise _error(400, f"Upload at most {MAX_UPLOAD_FILES} files at a time, as multipart form data.") from None
    try:
        files = [f for f in form.getlist("files") if isinstance(f, UploadFile)]
        if not files:
            raise _error(422, "Choose at least one file.")
        items = []
        for f in files:
            data = await f.read(MAX_UPLOAD_BYTES + 1)  # one byte over the cap is enough to reject it
            items.append((f.filename or "", data))
    finally:
        await form.close()
    try:
        saved, rejected, replaced = _kb().save_uploads(items)
        if not saved:
            raise _error(422, "None of these files can be indexed.", rejected=rejected)
        job = _kb().start_job("add", paths=saved)
    except Busy as exc:
        raise _error(409, str(exc)) from None
    audit.record(request, "documents.upload", ",".join(p.name for p in saved),
                 replaced=replaced, rejected=[r["name"] for r in rejected], job=job["id"])
    return {"job": job, "rejected": rejected, "replaced": replaced}


@app.get("/api/documents/{name}")
def document(name: str):
    try:
        return _kb().document(name)
    except NotFound:
        raise _error(404, "This document isn't in the knowledge base.") from None


@app.post("/api/documents/{name}/reindex")
def reindex_document(name: str, request: Request):
    try:
        job = _kb().start_job("reindex-doc", doc=name)
        audit.record(request, "documents.reindex", name, job=job["id"])
        return {"job": job}
    except NotFound:
        raise _error(404, "This document isn't in the knowledge base.") from None
    except Busy as exc:
        raise _error(409, str(exc)) from None


@app.delete("/api/documents/{name}")
def remove_document(name: str, request: Request):
    try:
        job = _kb().start_job("remove", doc=name)
        audit.record(request, "documents.remove", name, job=job["id"])
        return {"job": job}
    except NotFound:
        raise _error(404, "This document isn't in the knowledge base.") from None
    except Busy as exc:
        raise _error(409, str(exc)) from None


@app.post("/api/reindex")
def reindex_all(request: Request):
    try:
        job = _kb().start_job("reindex")
        audit.record(request, "index.rebuild", job=job["id"])
        return {"job": job}
    except Busy as exc:
        raise _error(409, str(exc)) from None


@app.get("/api/jobs/current")
def current_job():
    return {"job": _kb().status()["job"]}


@app.get("/api/settings")
def get_settings():
    return _kb().settings_view()


@app.put("/api/settings")
def put_settings(values: dict, request: Request):
    try:
        old = dict(_kb().settings)
        result = _kb().update_settings(values)
        new = result["values"]
        changed = sorted(k for k in new if old.get(k) != new.get(k))
        audit.record(request, "settings.update", ",".join(changed),
                     before=audit.digest(old), after=audit.digest(new),
                     job=(result.get("job") or {}).get("id"))
        return result
    except SettingsError as exc:
        raise _error(422, "Fix the highlighted settings.", fields=exc.errors) from None
    except Busy as exc:
        raise _error(409, str(exc)) from None


@app.post("/api/settings/estimate")
def estimate(body: EstimateBody):
    if not (128 <= body.chunk_size <= 1536 and 0 <= body.chunk_overlap < body.chunk_size):
        raise _error(422, "Overlap must be smaller than the passage size.")
    return {"passages": _kb().estimate(body.chunk_size, body.chunk_overlap)}


@app.post("/api/cache/clear")
def clear_cache(request: Request):
    audit.record(request, "cache.clear")
    return _kb().clear_cache()


@app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "DELETE"])
def api_not_found(rest: str):
    return JSONResponse({"detail": {"message": "Not found."}}, status_code=404)


# ---------------------------------------------------------------- web UI

if (WEB_DIST / "assets").exists():
    app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="assets")


@app.get("/{path:path}", include_in_schema=False)
def spa(path: str):
    index = WEB_DIST / "index.html"
    if not index.exists():
        return JSONResponse(
            {"detail": {"message": "The web UI is not built. Run ./run.sh, or: cd web && npm install && npm run build"}},
            status_code=503,
        )
    candidate = (WEB_DIST / path).resolve()
    if path and candidate.is_file() and WEB_DIST.resolve() in candidate.parents:
        return FileResponse(candidate, headers={"Cache-Control": "no-cache"})
    # The API token goes into the page, not a cookie: other sites can neither read it nor have
    # the browser send it for them. no-store, so a cached page never holds an old token.
    html = index.read_text(encoding="utf-8").replace(
        "</head>", f'<meta name="kb-token" content="{API_TOKEN}">\n</head>', 1
    )
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})
