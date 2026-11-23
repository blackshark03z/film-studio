import asyncio

import pytest

from core.local_api_guard import (
    LocalApiGuard,
    ensure_local_api_token,
    local_hosts,
    local_origins,
)

HOST = "127.0.0.1:8000"
ORIGIN = "http://127.0.0.1:8000"


class _Inner:
    def __init__(self):
        self.calls = []

    async def __call__(self, scope, receive, send):
        self.calls.append(scope["type"])


def _scope(path, headers=None, kind="http", method="GET"):
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {"type": kind, "path": path, "headers": raw}
    if kind == "http":
        scope["method"] = method
    return scope


def _run(guard, scope):
    sent = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        sent.append(message)

    asyncio.run(guard(scope, receive, send))
    return sent


def _make(tmp_path):
    inner = _Inner()
    guard = LocalApiGuard(inner, token_file=tmp_path / "tok", allowed_hosts=local_hosts("127.0.0.1", 8000))
    return guard, inner


def _status(sent):
    return sent[0]["status"]


def test_same_origin_get_passes(tmp_path):
    guard, inner = _make(tmp_path)
    sent = _run(guard, _scope("/api/accounts", {"host": HOST, "sec-fetch-site": "same-origin"}))
    assert inner.calls == ["http"] and sent == []


def test_same_origin_post_with_allowed_origin_passes(tmp_path):
    guard, inner = _make(tmp_path)
    sent = _run(guard, _scope("/api/render", {"host": HOST, "origin": ORIGIN}, method="POST"))
    assert inner.calls == ["http"] and sent == []


def test_foreign_origin_403(tmp_path):
    guard, inner = _make(tmp_path)
    sent = _run(guard, _scope("/api/accounts", {"host": HOST, "origin": "http://evil.example"}))
    assert _status(sent) == 403 and inner.calls == []


def test_null_origin_403(tmp_path):
    guard, inner = _make(tmp_path)
    sent = _run(guard, _scope("/api/accounts", {"host": HOST, "origin": "null"}))
    assert _status(sent) == 403 and inner.calls == []


def test_rebinding_host_403(tmp_path):
    guard, inner = _make(tmp_path)
    headers = {"host": "evil.example:8000", "origin": "http://evil.example:8000", "sec-fetch-site": "same-origin"}
    sent = _run(guard, _scope("/api/accounts", headers))
    assert _status(sent) == 403 and inner.calls == []


def test_no_headers_401(tmp_path):
    guard, inner = _make(tmp_path)
    sent = _run(guard, _scope("/api/accounts", {"host": HOST}))
    assert _status(sent) == 401 and inner.calls == []
    assert b"Local API authentication required" in sent[1]["body"]
    sent = _run(guard, _scope("/api/accounts"))
    assert _status(sent) == 403  # no Host header at all is not an allowed host


def test_valid_bearer_passes(tmp_path):
    guard, inner = _make(tmp_path)
    token = ensure_local_api_token(tmp_path / "tok")
    sent = _run(guard, _scope("/api/accounts", {"host": HOST, "authorization": f"Bearer {token}"}))
    assert inner.calls == ["http"] and sent == []


def test_wrong_bearer_401(tmp_path):
    guard, inner = _make(tmp_path)
    sent = _run(guard, _scope("/api/accounts", {"host": HOST, "authorization": "Bearer nope", "origin": ORIGIN}))
    assert _status(sent) == 401 and inner.calls == []


def test_non_api_paths_pass_without_headers(tmp_path):
    guard, inner = _make(tmp_path)
    assert _run(guard, _scope("/")) == []
    assert _run(guard, _scope("/static/x.js")) == []
    assert _run(guard, {"type": "lifespan"}) == []
    assert len(inner.calls) == 3
    assert not (tmp_path / "tok").exists()


def test_websocket_allowed_origin_passes(tmp_path):
    guard, inner = _make(tmp_path)
    sent = _run(guard, _scope("/ws", {"host": HOST, "origin": ORIGIN}, kind="websocket"))
    assert inner.calls == ["websocket"] and sent == []


def test_websocket_foreign_origin_closed(tmp_path):
    guard, inner = _make(tmp_path)
    sent = _run(guard, _scope("/ws", {"host": HOST, "origin": "http://evil.example"}, kind="websocket"))
    assert sent == [{"type": "websocket.close", "code": 1008}] and inner.calls == []


def test_websocket_no_origin_no_bearer_closed(tmp_path):
    guard, inner = _make(tmp_path)
    sent = _run(guard, _scope("/ws", {"host": HOST}, kind="websocket"))
    assert sent == [{"type": "websocket.close", "code": 1008}] and inner.calls == []


def test_websocket_bearer_without_origin_passes(tmp_path):
    guard, inner = _make(tmp_path)
    token = ensure_local_api_token(tmp_path / "tok")
    sent = _run(guard, _scope("/ws", {"host": HOST, "authorization": f"Bearer {token}"}, kind="websocket"))
    assert inner.calls == ["websocket"] and sent == []


def test_websocket_foreign_origin_with_valid_bearer_passes(tmp_path):
    # same rule as HTTP: a presented bearer decides; a browser page cannot set Authorization on a WebSocket
    guard, inner = _make(tmp_path)
    token = ensure_local_api_token(tmp_path / "tok")
    hdrs = {"host": HOST, "origin": "http://evil.example", "authorization": f"Bearer {token}"}
    sent = _run(guard, _scope("/ws", hdrs, kind="websocket"))
    assert inner.calls == ["websocket"] and sent == []


@pytest.mark.parametrize("origin", ["http://evil.example", ORIGIN])
def test_websocket_bad_bearer_closed_whatever_the_origin(tmp_path, origin):
    guard, inner = _make(tmp_path)
    hdrs = {"host": HOST, "origin": origin, "authorization": "Bearer nope"}
    sent = _run(guard, _scope("/ws", hdrs, kind="websocket"))
    assert sent == [{"type": "websocket.close", "code": 1008}] and inner.calls == []


def test_websocket_ipv6_loopback_host_and_origin_pass(tmp_path):
    guard = LocalApiGuard(_Inner(), token_file=tmp_path / "tok", allowed_hosts=local_hosts("::1", 8000))
    sent = _run(guard, _scope("/ws", {"host": "[::1]:8000", "origin": "http://[::1]:8000"}, kind="websocket"))
    assert sent == [] and guard.app.calls == ["websocket"]


def test_token_file_created_once_and_stable(tmp_path):
    path = tmp_path / "sub" / "tok"
    g1 = LocalApiGuard(_Inner(), token_file=path, allowed_hosts=[HOST])
    g2 = LocalApiGuard(_Inner(), token_file=path, allowed_hosts=[HOST])
    assert not path.exists()  # construction is lazy
    _run(g1, _scope("/api/x", {"host": HOST, "sec-fetch-site": "same-origin"}))
    assert not path.exists()  # same-origin path needs no token
    _run(g1, _scope("/api/x", {"host": HOST, "authorization": "Bearer x"}))
    assert path.exists()
    first = path.read_text()
    _run(g2, _scope("/api/x", {"host": HOST, "authorization": "Bearer x"}))
    assert path.read_text() == first and len(first.strip()) >= 32
    assert ensure_local_api_token(path) == first.strip()


def test_empty_token_file_is_error(tmp_path):
    path = tmp_path / "tok"
    path.write_text("")
    with pytest.raises(RuntimeError):
        ensure_local_api_token(path)


def test_local_hosts_and_origins():
    base = {"127.0.0.1:9", "localhost:9", "[::1]:9"}
    assert local_hosts("0.0.0.0", 9) == base
    assert local_hosts("::", 9) == base
    assert local_hosts("10.0.0.5", 9) == base | {"10.0.0.5:9"}
    # browsers send IPv6 Host values bracketed
    assert local_hosts("::1", 9) == base
    assert local_hosts("fe80::1", 9) == base | {"[fe80::1]:9"}
    assert local_hosts("[fe80::1]", 9) == base | {"[fe80::1]:9"}
    assert "http://[::1]:9" in local_origins(local_hosts("::1", 9))
    assert local_origins(["a:1"]) == {"http://a:1"}


def test_app_wires_guard_and_cors_without_wildcard(tmp_path):
    studio_app = pytest.importorskip("app")
    classes = [m.cls for m in studio_app.app.user_middleware]
    assert LocalApiGuard in classes
    cors = next(m for m in studio_app.app.user_middleware if m.cls.__name__ == "CORSMiddleware")
    assert "*" not in cors.kwargs["allow_origins"]
    # user_middleware[0] is the outermost layer
    assert classes[0] is LocalApiGuard
