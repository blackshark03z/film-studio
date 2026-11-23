"""Pure ASGI guard for the local Muse Studio API.

The studio listens on a loopback port, but any web page open in the Owner's browser can still send requests to it. This
middleware lets `/api/*` (HTTP) and `/ws` (websocket) through only for:
  - the bundled web UI (same origin: allowed Host + allowed Origin or `Sec-Fetch-Site: same-origin`), or
  - a local client that presents the local bearer token stored in a 0600 file.
Everything else (lifespan, `/`, `/static/...`) passes straight through.
"""
import json
import os
import secrets
from pathlib import Path
from typing import Any, Awaitable, Callable, FrozenSet, Iterable, List, Optional, Tuple

Scope = dict
Receive = Callable[[], Awaitable[dict]]
Send = Callable[[dict], Awaitable[None]]

_ANY_ADDRESS = ("0.0.0.0", "::", "")


def local_hosts(host: str, port: int) -> FrozenSet[str]:
    """Host header values the local server legitimately answers to."""
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    if host not in _ANY_ADDRESS:
        literal = host.strip("[]")
        hosts.add(f"[{literal}]:{port}" if ":" in literal else f"{literal}:{port}")  # IPv6 literals are bracketed
    return frozenset(hosts)


def local_origins(hosts: Iterable[str]) -> FrozenSet[str]:
    """Origins of the bundled web UI for the given Host values."""
    return frozenset(f"http://{h}" for h in hosts)


def ensure_local_api_token(path: Path) -> str:
    """Create the token file once (exclusive create, 0600) and return its content. Never prints or logs the token."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        try:
            os.write(fd, secrets.token_urlsafe(32).encode("ascii"))
        finally:
            os.close(fd)
    token = path.read_text(encoding="ascii").strip()
    if not token:
        raise RuntimeError(f"Local API token file is empty: {path}")
    return token


def _headers(scope: Scope) -> dict:
    out: dict = {}
    for key, value in scope.get("headers") or []:
        out.setdefault(key.decode("latin-1").lower(), value.decode("latin-1"))
    return out


class LocalApiGuard:
    def __init__(self, app: Any, *, token_file: Path, allowed_hosts: Iterable[str]):
        self.app = app
        self._token_file = Path(token_file)
        self._allowed_hosts = frozenset(allowed_hosts)
        self._allowed_origins = local_origins(self._allowed_hosts)
        self._token: Optional[str] = None

    def _get_token(self) -> str:
        if self._token is None:
            self._token = ensure_local_api_token(self._token_file)
        return self._token

    def _bearer_ok(self, value: str) -> bool:
        expected = f"Bearer {self._get_token()}"
        return secrets.compare_digest(value.encode("utf-8"), expected.encode("utf-8"))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope.get("type")
        path = scope.get("path", "")
        if kind == "http" and (path == "/api" or path.startswith("/api/")):
            refusal = self._check_http(_headers(scope))
            if refusal is not None:
                await self._respond(send, *refusal)
                return
        elif kind == "websocket" and path == "/ws":
            if not self._check_ws(_headers(scope)):
                await receive()  # ASGI: consume websocket.connect before closing
                await send({"type": "websocket.close", "code": 1008})
                return
        await self.app(scope, receive, send)

    def _check_http(self, headers: dict) -> Optional[Tuple[int, str]]:
        if headers.get("host") not in self._allowed_hosts:
            return 403, "Host not allowed"
        auth = headers.get("authorization")
        if auth is not None:
            if self._bearer_ok(auth):
                return None
            return 401, "Local API authentication required"
        origin = headers.get("origin")
        if origin is not None:
            if origin in self._allowed_origins:
                return None
            return 403, "Origin not allowed"
        if headers.get("sec-fetch-site") == "same-origin":
            return None
        return 401, "Local API authentication required"

    def _check_ws(self, headers: dict) -> bool:
        if headers.get("host") not in self._allowed_hosts:
            return False
        auth = headers.get("authorization")
        if auth is not None:  # same rule as HTTP: a presented bearer decides (a browser page cannot set it)
            return self._bearer_ok(auth)
        origin = headers.get("origin")
        return origin is not None and origin in self._allowed_origins

    @staticmethod
    async def _respond(send: Send, status: int, detail: str) -> None:
        body = json.dumps({"detail": detail}).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        })
        await send({"type": "http.response.body", "body": body})
