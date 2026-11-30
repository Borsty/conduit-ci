"""HTTP layer: a declarative router, the request object and the handler that ties them together.

Routes live in ``conduit_server.api.*`` and are registered with ``@route(method, pattern, ...)``. A route function gets a
``Request`` plus the named groups of its pattern and returns the response body (200, JSON), ``None`` (204), a
``Reply`` (any status and headers) or a ``Stream`` (Server-Sent Events).

Access rules, checked here and nowhere else:
  public=True   no login needed
  role          minimum role: "viewer" (default for GET), "dev" (default for writes) or "admin".
                API tokens count as dev and never as admin.
  by            "user" (browser session only) or "token" (API token only); otherwise both.
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from typing import Callable, Iterator
from urllib.parse import parse_qs, unquote, urlparse

from . import accounts
from . import metrics
from .settings import BASE, MAX_BODY, MAX_STREAMS, PROXY_HOPS, STATIC

RANK = {"viewer": 0, "dev": 1, "token": 1, "admin": 2}


@dataclass
class Reply:
    code: int
    body: object = None
    headers: list[tuple[str, str]] = field(default_factory=list)
    ctype: str = "application/json"


def created(body) -> Reply:
    return Reply(201, body)


def redirect(location: str, *cookies: str) -> Reply:
    return Reply(302, None, [("Location", location)] + [("Set-Cookie", c) for c in cookies])


@dataclass
class Stream:
    frames: Iterator[str]


@dataclass
class File:
    """A file sent in chunks (artifact downloads); ``name`` becomes the download name."""
    path: object
    name: str
    ctype: str = "application/octet-stream"
    temp: bool = False   # delete after sending (downloaded from S3)
    view: bool = False   # an HTML report shown in the browser instead of downloaded, sandboxed (VIEW_HEADERS)


@dataclass
class Route:
    method: str
    pattern: re.Pattern
    fn: Callable
    public: bool
    role: str
    by: str | None


ROUTES: list[Route] = []


def route(method: str, pattern: str, *, public=False, role=None, by=None):
    def register(fn):
        default = "viewer" if method == "GET" else "dev"
        ROUTES.append(Route(method, re.compile(pattern), fn, public, role or default, by))
        return fn
    return register


class Request:
    def __init__(self, handler: "Handler", method: str, path: str, query: dict):
        self.handler, self.method, self.path, self.q = handler, method, path, query
        self.headers = handler.headers
        self.kind = self.name = self.role = self.scope = self.trigger = None   # set after authentication
        self._body = self._raw = None

    def raw(self) -> bytes:
        if self._raw is None:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise ValueError("body too large")
            self._raw = self.handler.rfile.read(n) if n else b""
        return self._raw

    def save_body(self, dest, limit: int) -> tuple[int, str]:
        """Streams the request body (larger than MAX_BODY) into ``dest``; returns (size, sha256 hex)."""
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            self.handler.close_connection = True   # the unread body would be parsed as the next request
            raise ValueError(f"file larger than {limit // 1048576} MB")
        h, left = hashlib.sha256(), n
        with open(dest, "wb") as f:
            while left:
                chunk = self.handler.rfile.read(min(left, 1 << 20))
                if not chunk:
                    raise ValueError("upload ended early")
                f.write(chunk)
                h.update(chunk)
                left -= len(chunk)
        self._raw = b""
        return n, h.hexdigest()

    def body(self) -> dict:
        if self._body is None:
            raw = self.raw()
            self._body = json.loads(raw) if raw else {}
        return self._body

    def cookie(self, name: str) -> str | None:
        m = re.search(rf"(?:^|;\s*){name}=([A-Za-z0-9_-]+)", self.headers.get("Cookie", ""))
        return m.group(1) if m else None

    def ip(self) -> str:
        # Each trusted proxy appends the address it saw on the right of X-Forwarded-For; entries further left can be
        # forged by the client. With N proxies the client is the N-th entry from the right.
        xff = [x.strip() for x in self.headers.get("X-Forwarded-For", "").split(",") if x.strip()]
        if len(xff) >= PROXY_HOPS:
            return xff[-PROXY_HOPS]
        return xff[0] if xff else self.headers.get("X-Real-IP") or self.handler.client_address[0]

    def session_user(self) -> str | None:
        return accounts.session_user(self.cookie(accounts.SESSION_COOKIE))

    def bearer(self) -> str | None:
        a = self.headers.get("Authorization", "")
        info = accounts.token_info(a[7:].strip()) if a.startswith("Bearer ") else None
        self.scope = info[1] if info else None
        self.trigger = info[2] if info else None
        return info[0] if info else None

    def authenticate(self) -> bool:
        """Session cookie or API token. Cookie writes need the header X-Conduit: 1 (CSRF protection)."""
        user = self.session_user()
        if user and accounts.role_of(user):
            if self.method != "GET" and self.headers.get("X-Conduit") != "1":
                return False
            self.kind, self.name, self.role = "user", user, accounts.role_of(user)
            return True
        token = self.bearer()
        if token:
            self.kind, self.name, self.role = "token", token, "token"
            return True
        return False

    @property
    def is_user(self) -> bool:
        return self.kind == "user"


def _find(method: str, path: str, public: bool):
    for r in ROUTES:
        if r.public == public and r.method == method:
            m = r.pattern.fullmatch(path)
            if m:
                yield r, {k: unquote(v) if v is not None else None for k, v in m.groupdict().items()}


def dispatch(req: Request, path: str):
    for r, args in _find(req.method, path, public=True):
        return r.fn(req, **args)
    if not req.authenticate():
        return Reply(401, {"error": "not signed in"})
    for r, args in _find(req.method, path, public=False):
        if r.by and r.by != req.kind:
            continue
        if RANK[req.role] < RANK[r.role]:
            writes = r.method != "GET"
            msg = "read-only access (role viewer)" if req.role == "viewer" and writes else "admins only"
            return Reply(403, {"error": msg})
        return r.fn(req, **args)
    return Reply(404 if req.is_user else 403, {"error": "unknown route or not allowed"})


# Sent on every response, so the server is safe without a proxy that adds them. The UI has no inline scripts
# (event delegation only); style attributes set from JS need style-src-attr.
SECURITY_HEADERS = (
    ("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self'; style-src-attr 'unsafe-inline'; "
                                "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "same-origin"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
)


# An HTML artifact (test report, coverage) shown in the browser. It comes from a pipeline, so it is sandboxed: an
# opaque origin (no allow-same-origin), so its scripts cannot read the UI or call the API with the viewer's session
# (the cookie is SameSite=Strict and HttpOnly as well), no forms, no fetch. Inline and https: scripts, styles and
# fonts stay allowed, since report generators bundle or link them.
VIEW_HEADERS = (
    ("Content-Security-Policy", "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox; default-src 'none'; "
                                "script-src 'unsafe-inline' 'unsafe-eval' https: data: blob:; style-src 'unsafe-inline' https: data:; "
                                "img-src https: data: blob:; font-src https: data:; connect-src 'none'; form-action 'none'; "
                                "frame-ancestors 'none'; base-uri 'none'"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
)


class Handler(BaseHTTPRequestHandler):
    server_version = "conduit"
    sys_version = ""
    stream_slots = threading.BoundedSemaphore(MAX_STREAMS)
    mcp = None   # set by conduit_server.api (avoids an import cycle)

    def log_message(self, fmt, *args):  # no access log (privacy, like sjandt-web)
        pass

    def do_GET(self):
        self.handle_method("GET")

    do_HEAD = do_GET

    def do_POST(self):
        self.handle_method("POST")

    def do_PUT(self):
        self.handle_method("PUT")

    def do_DELETE(self):
        self.handle_method("DELETE")

    def do_PATCH(self):
        self.handle_method("PATCH")

    def handle(self):   # one thread per connection, kept for keep-alive requests
        metrics.conns.add(1)
        try:
            super().handle()
        finally:
            metrics.conns.add(-1)

    def handle_method(self, method):
        metrics.request()
        metrics.inflight.add(1)
        try:
            self._handle_method(method)
        finally:
            metrics.inflight.add(-1)

    def _handle_method(self, method):
        u = urlparse(self.path)
        if u.path == BASE:
            return self.reply(redirect(BASE + "/"))
        if not u.path.startswith(BASE + "/"):
            return self.reply(Reply(404, {"error": "not found"}))
        path = u.path[len(BASE):]
        req = Request(self, method, path, {k: v[0] for k, v in parse_qs(u.query).items()})
        try:
            if path == "/mcp":
                result = self.mcp.http(req)
            elif path.startswith("/api/"):
                result = dispatch(req, path[4:])
            elif method == "GET":
                result = self.static(path)
            else:
                result = Reply(405, {"error": "method not allowed"})
        except (ValueError, json.JSONDecodeError) as e:
            result = Reply(400, {"error": str(e)})
        except PermissionError as e:
            result = Reply(403, {"error": str(e)})
        except KeyError as e:
            result = Reply(404, {"error": f"not found: {e}"})
        if isinstance(result, Stream):
            return self.stream(result)
        if isinstance(result, File):
            return self.send_file(result)
        self.reply(result if isinstance(result, Reply) else Reply(204) if result is None else Reply(200, result))

    def reply(self, r: Reply):
        body = r.body
        raw = b"" if body is None else body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(r.code)
        charset = "; charset=utf-8" if r.ctype.startswith(("application/json", "text/")) else ""
        self.send_header("Content-Type", r.ctype + charset)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        for k, v in SECURITY_HEADERS:
            self.send_header(k, v)
        for k, v in r.headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def send_file(self, f: File):
        size = os.path.getsize(f.path)
        safe = re.sub(r'[^A-Za-z0-9._-]', "_", f.name.rsplit("/", 1)[-1])[:100] or "file"
        self.send_response(200)
        head = (("Content-Type", "text/html; charset=utf-8"), ("Content-Disposition", f'inline; filename="{safe}"'),
                *VIEW_HEADERS) if f.view else (("Content-Type", f.ctype), ("Content-Disposition", f'attachment; filename="{safe}"'),
                                               *SECURITY_HEADERS)
        for k, v in (("Content-Length", str(size)), ("Cache-Control", "no-store"), *head):
            self.send_header(k, v)
        self.end_headers()
        if self.command == "HEAD":
            if f.temp:
                os.unlink(f.path)
            return
        try:
            with open(f.path, "rb") as fh:
                while chunk := fh.read(1 << 20):
                    self.wfile.write(chunk)
        finally:
            if f.temp:
                os.unlink(f.path)

    def static(self, path) -> Reply:
        rel = path.lstrip("/") or "index.html"
        f = (STATIC / rel).resolve()
        if not f.is_relative_to(STATIC.resolve()) or not f.is_file():
            f = STATIC / "index.html"   # single-page app: unknown paths get the UI
        return Reply(200, f.read_bytes(), ctype=mimetypes.guess_type(f.name)[0] or "application/octet-stream")

    def stream(self, s: Stream):
        if not self.stream_slots.acquire(blocking=False):
            return self.reply(Reply(503, {"error": "too many streams"}))   # the UI falls back to polling
        metrics.streams.add(1)
        metrics.inflight.add(-1)   # a stream is a held slot, not a request in flight
        try:
            self.send_response(200)
            for k, v in (("Content-Type", "text/event-stream; charset=utf-8"), ("Cache-Control", "no-store"),
                         ("X-Accel-Buffering", "no"), ("Connection", "close")):
                self.send_header(k, v)
            self.end_headers()
            self.close_connection = True
            for frame in s.frames:
                self.wfile.write(frame.encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        finally:
            close = getattr(s.frames, "close", None)
            if close:
                close()   # runs the generator's cleanup (e.g. agent disconnected) now, not at garbage collection
            metrics.inflight.add(1)
            metrics.streams.add(-1)
            self.stream_slots.release()
