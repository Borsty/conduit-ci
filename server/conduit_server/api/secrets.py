"""Secrets: /secrets/NAME is global, /secrets/WS/NAME belongs to a workspace (stored as ``WS/NAME``).
Plain text only for API tokens (runners), never for the UI."""
from .. import accounts, audit, vault
from ..inputs import clean_ws
from ..store import one, rows, write
from ..web import Reply, route

SECRET = "/secrets/(?:(?P<ws>[a-z0-9][a-z0-9_-]{0,31})/)?(?P<name>[A-Za-z0-9_]{1,64})"


def _key(ws, name) -> str:
    if ws:
        clean_ws(ws)
        return f"{ws}/{name}"
    return name


@route("GET", "/secrets")
def list_secrets(req):
    return rows("SELECT name, type, updated, updated_by FROM secrets ORDER BY name")


@route("GET", SECRET, by="token")
def read_secret(req, ws, name):
    ws = ws or req.q.get("ws")
    if not ws and req.q.get("run"):
        r = one("SELECT workspace FROM runs WHERE id=?", (req.q["run"],))
        ws = r["workspace"] if r else None
    where = " ".join(x for x in (f"ws={ws}" if ws else "", f"run={req.q['run']}" if req.q.get("run") else "") if x)
    if not accounts.scope_allows(req.scope, name):
        audit.log(req.name, "secret.denied", name, where)
        return Reply(403, {"error": f"token {req.name} may not read secret {name}"})
    value, kind = vault.secret(name, ws)
    audit.log(req.name, "secret.read", name, where)
    return {"name": name, "value": value, "type": kind}


@route("PUT", SECRET, role="admin", by="user")
def save_secret(req, ws, name):
    key = _key(ws, name)
    b = req.body()
    kind = b.get("type") or ""
    if kind not in vault.TYPES:
        raise ValueError("type must be key, token, login, file or empty (text)")
    if kind == "login":   # stored as username:password
        user, pw = str(b.get("username") or ""), str(b.get("password") or "")
        if not user or not pw or ":" in user:
            raise ValueError("username (without ':') and password are required")
        v = f"{user}:{pw}"
    else:
        v = b.get("value")
        if not isinstance(v, str) or not v:
            raise ValueError("value missing")
        if kind == "key" and not v.lstrip().startswith("-----BEGIN"):
            raise ValueError("a private key starts with -----BEGIN")
    vault.store_secret(key, v, req.name, kind)
    audit.log(req.name, "secret.set", key)


@route("DELETE", SECRET, role="admin", by="user")
def delete_secret(req, ws, name):
    if write("DELETE FROM secrets WHERE name=?", (_key(ws, name),)).rowcount:
        audit.log(req.name, "secret.delete", _key(ws, name))
