"""HTTP checks: Host allowlist, CSRF, content type, rate limits, headers, docs, upload caps.

The knowledge base is replaced with a stub, so no Gemini calls or index files are involved.
"""
from typing import ClassVar

import pytest
from fastapi.testclient import TestClient

import server.app as appmod
from server import auth, security
from server.security import API_TOKEN

WEB = {"X-KB-Token": API_TOKEN}


class StubKB:
    settings: ClassVar[dict] = {"kb_name": "x"}

    def status(self):
        return {"ok": True, "job": None}

    def start_job(self, kind, paths=None, doc=None):
        return {"id": "job1", "kind": kind}

    def reset_conversation(self):
        return {"exchanges": []}

    def ask(self, question, rerank):
        yield {"type": "done"}


@pytest.fixture
def client(monkeypatch, tmp_path):
    security.LIMITER.__init__()  # each test starts with empty rate-limit and daily counts
    monkeypatch.setattr(appmod, "kb", StubKB())
    monkeypatch.setattr(appmod.audit, "AUDIT_FILE", tmp_path / "audit.log")
    monkeypatch.setattr(appmod.audit, "STATE_DIR", tmp_path)
    c = TestClient(appmod.app)  # not a context manager: the real lifespan doesn't run
    c.cookies.set(auth.COOKIE, auth.SESSIONS.create("test"))  # signed in, as the UI is after login
    return c


@pytest.fixture
def anon(monkeypatch, tmp_path):
    security.LIMITER.__init__()
    auth.SESSIONS.clear()
    monkeypatch.setattr(appmod, "kb", StubKB())
    monkeypatch.setattr(appmod.audit, "AUDIT_FILE", tmp_path / "audit.log")
    monkeypatch.setattr(appmod.audit, "STATE_DIR", tmp_path)
    return TestClient(appmod.app)


# ---------------------------------------------------------------- login

def test_api_needs_a_session(anon):
    assert anon.get("/api/status", headers=WEB).status_code == 401
    assert anon.get("/api/me", headers=WEB).status_code == 401
    assert anon.post("/api/reindex", headers=WEB).status_code == 401


def test_wrong_password_is_rejected_and_logged(anon, tmp_path):
    r = anon.post("/api/login", headers=WEB, json={"username": "test", "password": "nope"})
    assert r.status_code == 401
    assert auth.COOKIE not in r.cookies
    assert '"action": "auth.login_failed"' in (tmp_path / "audit.log").read_text()


def test_login_sets_a_safe_cookie_and_opens_the_api(anon, tmp_path):
    r = anon.post("/api/login", headers=WEB, json={"username": "test", "password": "test"})
    assert r.status_code == 200 and r.json() == {"user": "test"}
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert anon.get("/api/me", headers=WEB).json() == {"user": "test"}
    assert anon.get("/api/status", headers=WEB).status_code == 200
    anon.post("/api/reindex", headers=WEB)
    assert '"user": "test", "client"' in (tmp_path / "audit.log").read_text()


def test_logout_ends_the_session(anon):
    anon.post("/api/login", headers=WEB, json={"username": "test", "password": "test"})
    sid = anon.cookies.get(auth.COOKIE)
    assert anon.post("/api/logout", headers=WEB).status_code == 200
    anon.cookies.set(auth.COOKIE, sid)  # replaying the old cookie must not work
    assert anon.get("/api/status", headers=WEB).status_code == 401


def test_login_needs_the_page_token(anon):
    r = anon.post("/api/login", json={"username": "test", "password": "test"})
    assert r.status_code == 401 and auth.COOKIE not in r.cookies


def test_credentials_come_from_the_environment(anon, monkeypatch):
    monkeypatch.setenv("KB_LOGIN_USER", "demo")
    monkeypatch.setenv("KB_LOGIN_PASSWORD", "s3cret-pass")
    assert anon.post("/api/login", headers=WEB, json={"username": "test", "password": "test"}).status_code == 401
    assert anon.post("/api/login", headers=WEB, json={"username": "demo", "password": "s3cret-pass"}).status_code == 200


def test_password_guessing_is_rate_limited(anon, monkeypatch):
    monkeypatch.setenv("KB_LOGIN_PER_MINUTE", "3")
    codes = [anon.post("/api/login", headers=WEB, json={"username": "test", "password": f"x{i}"}).status_code for i in range(4)]
    assert codes == [401, 401, 401, 429]


def test_expired_session_is_rejected(anon, monkeypatch):
    sid = auth.SESSIONS.create("test")
    monkeypatch.setattr(auth.time, "time", lambda: 10 ** 12)
    anon.cookies.set(auth.COOKIE, sid)
    assert anon.get("/api/status", headers=WEB).status_code == 401


def test_unknown_host_is_rejected(client):
    # H1: DNS rebinding sends the attacker's host name.
    r = client.get("/api/status", headers={"Host": "evil.example"})
    assert r.status_code == 400


def test_known_host_works_and_has_security_headers(client):
    r = client.get("/api/status", headers=WEB)
    assert r.status_code == 200
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert "img-src 'self' data:" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/reindex"),
    ("POST", "/api/cache/clear"),
    ("POST", "/api/conversation/reset"),
    ("POST", "/api/documents"),
    ("DELETE", "/api/documents/a.pdf"),
    ("PUT", "/api/settings"),
])
def test_changes_need_the_token(client, method, path):
    # H2: a cross-site HTML form can't add a custom header, and other sites don't have the token.
    assert client.request(method, path).status_code == 401
    assert client.request(method, path, headers={"X-KB-Token": "wrong"}).status_code == 401


@pytest.mark.parametrize("path", ["/api/status", "/api/conversation", "/api/documents", "/api/settings"])
def test_reads_need_the_token_too(client, path):
    assert client.get(path).status_code == 401


def test_reads_from_another_origin_are_rejected(client):
    r = client.get("/api/status", headers={**WEB, "Origin": "https://evil.example"})
    assert r.status_code == 403


def test_page_carries_the_token(client, monkeypatch, tmp_path):
    (tmp_path / "index.html").write_text("<html><head><title>x</title></head><body></body></html>")
    monkeypatch.setattr(appmod, "WEB_DIST", tmp_path)
    r = client.get("/")
    assert r.status_code == 200
    assert f'<meta name="kb-token" content="{API_TOKEN}">' in r.text
    assert r.headers["cache-control"] == "no-store"


def test_cross_origin_request_is_rejected_even_with_header(client):
    r = client.post("/api/reindex", headers={**WEB, "Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/reindex", headers={**WEB, "Origin": "null"})
    assert r.status_code == 403


def test_same_origin_request_is_allowed_and_audited(client, tmp_path):
    r = client.post("/api/reindex", headers={**WEB, "Origin": "http://testserver"})
    assert r.status_code == 200
    log = (tmp_path / "audit.log").read_text()
    assert '"action": "index.rebuild"' in log


def test_json_routes_need_json_content_type(client):
    r = client.post("/api/ask", headers={**WEB, "Content-Type": "text/plain"}, content='{"question": "hi"}')
    assert r.status_code == 415
    r = client.post("/api/ask", headers=WEB, content='{"question": "hi"}')  # no Content-Type (Blob trick)
    assert r.status_code == 415


def test_ask_is_rate_limited(client, monkeypatch):
    monkeypatch.setenv("KB_ASK_PER_MINUTE", "2")
    rs = [client.post("/api/ask", headers=WEB, json={"question": "hi"}) for _ in range(3)]
    assert [r.status_code for r in rs[:2]] == [200, 200]
    assert rs[2].status_code == 429
    assert int(rs[2].headers["retry-after"]) >= 1


def test_daily_cap_covers_all_clients(client, monkeypatch):
    monkeypatch.setenv("KB_DAILY_REQUEST_CAP", "1")
    first = client.post("/api/reindex", headers=WEB)
    second = client.post("/api/reindex", headers=WEB)
    assert first.status_code == 200
    assert second.status_code == 429 and "daily" in second.json()["detail"]["message"]


def test_settings_changes_count_as_indexing(client, monkeypatch):
    monkeypatch.setenv("KB_INDEX_PER_10_MINUTES", "1")
    client.post("/api/reindex", headers=WEB)
    r = client.put("/api/settings", headers=WEB, json={})
    assert r.status_code == 429


def test_openapi_docs_are_off_by_default(client):
    assert client.get("/api/docs", headers=WEB).status_code == 404
    assert client.get("/api/openapi.json", headers=WEB).status_code == 404


def test_options_preflight_is_not_granted(client):
    r = client.options("/api/reindex", headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "x-kb-token",
    })
    assert "access-control-allow-origin" not in r.headers


def test_upload_too_large_is_rejected_before_reading(client):
    r = client.post("/api/documents", headers={**WEB, "Content-Length": str(500 * 1024 * 1024)}, content=b"")
    assert r.status_code == 413


def test_upload_too_many_files_is_rejected(client):
    files = [("files", (f"f{i}.txt", b"hello world " * 5, "text/plain")) for i in range(25)]
    r = client.post("/api/documents", headers=WEB, files=files)
    assert r.status_code == 400
