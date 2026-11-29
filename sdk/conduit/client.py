"""Small HTTP client (stdlib only) for runner and agent. Auth: ``Authorization: Bearer <token>``."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "conduit" / "config.json"


LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def check_transport(server: str):
    """The token and every secret travel over this connection: refuse plain HTTP except to the own machine, or
    when CONDUIT_ALLOW_HTTP=1 says the network is private (e.g. the Compose network)."""
    u = urllib.parse.urlsplit(server)
    if u.scheme == "https" or (u.scheme == "http" and (u.hostname in LOCAL_HOSTS
                                                       or os.environ.get("CONDUIT_ALLOW_HTTP") == "1")):
        return
    raise SystemExit(f"[conduit] refusing {server!r}: use https:// (plain http only to localhost, "
                     "or set CONDUIT_ALLOW_HTTP=1 on a private network)")


class Client:
    def __init__(self, server: str, token: str):
        check_transport(server)
        self.server, self.token = server.rstrip("/"), token

    @classmethod
    def from_env(cls, server=None, token=None):
        cfg = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
        server = server or os.environ.get("CONDUIT_SERVER") or cfg.get("server")
        token = token or os.environ.get("CONDUIT_TOKEN") or cfg.get("token")
        if not token and os.environ.get("CONDUIT_TOKEN_FILE") and Path(os.environ["CONDUIT_TOKEN_FILE"]).exists():
            token = Path(os.environ["CONDUIT_TOKEN_FILE"]).read_text().strip()   # Docker Compose: created by the server
        return cls(server, token) if server and token else None

    def _req(self, method, path, body=None, timeout=30):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.server + path, data=data, method=method, headers={
            "Authorization": "Bearer " + self.token, "Content-Type": "application/json", "User-Agent": "conduit-runner/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            msg = e.read().decode(errors="replace")[:300]
            raise RuntimeError(f"{method} {path}: HTTP {e.code} {msg}") from None

    def stream(self, path, timeout=60):
        """Server-Sent Events: yields (event, data). The server sends a keepalive every 15 s, so a read timeout
        means the connection is dead (raises)."""
        req = urllib.request.Request(self.server + path, headers={
            "Authorization": "Bearer " + self.token, "Accept": "text/event-stream", "User-Agent": "conduit-runner/0.1"})
        try:
            r = urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"GET {path}: HTTP {e.code}") from None
        with r:
            event, data = "message", []
            for raw in r:
                line = raw.decode(errors="replace").rstrip("\r\n")
                if not line:
                    if data:
                        yield event, json.loads("\n".join(data))
                    event, data = "message", []
                elif line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].strip())

    def put_file(self, path, file, timeout=600):
        """PUT a file as the raw body (artifacts); streamed, not read into memory."""
        size = os.path.getsize(file)
        with open(file, "rb") as f:
            req = urllib.request.Request(self.server + path, data=f, method="PUT", headers={
                "Authorization": "Bearer " + self.token, "Content-Type": "application/octet-stream",
                "Content-Length": str(size), "User-Agent": "conduit-runner/0.1"})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return json.loads(r.read() or b"null")
            except urllib.error.HTTPError as e:
                raise RuntimeError(f"PUT {path}: HTTP {e.code} {e.read().decode(errors='replace')[:300]}") from None

    def get_file(self, path, dest, timeout=600):
        req = urllib.request.Request(self.server + path, headers={
            "Authorization": "Bearer " + self.token, "User-Agent": "conduit-runner/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"GET {path}: HTTP {e.code}") from None

    def get(self, path):
        return self._req("GET", path)

    def post(self, path, body, timeout=30):
        return self._req("POST", path, body, timeout)


def save_config(server, token):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps({"server": server, "token": token}))
    CONFIG.chmod(0o600)
