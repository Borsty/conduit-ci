"""Build monitor for wall screens: data, the pipelines shown, and the login-free monitor key."""
from .. import accounts, views
from ..store import rows, write
from ..web import Reply, created, route


@route("GET", "/monitor", public=True)   # session cookie or X-Monitor-Key
def monitor(req):
    if req.session_user() or accounts.monitor_key_ok(req.headers.get("X-Monitor-Key", "")):
        return views.monitor(req.q.get("ws"))
    return Reply(401, {"error": "nicht angemeldet"})


@route("GET", "/monitor/flags")
def flags(req):
    return [r["pipeline"] for r in rows("SELECT pipeline FROM monitor")]


@route("PUT", "/monitor/flags", by="user")
def set_flag(req):
    b = req.body()
    pl = str(b.get("pipeline", ""))[:64]
    if not pl:
        raise ValueError("pipeline fehlt")
    write("INSERT OR IGNORE INTO monitor VALUES (?)" if b.get("on") else "DELETE FROM monitor WHERE pipeline=?", (pl,))


@route("POST", "/monitor/key", role="admin", by="user")
def create_key(req):
    return created({"key": accounts.new_monitor_key()})


@route("DELETE", "/monitor/key", role="admin", by="user")
def delete_key(req):
    write("DELETE FROM settings WHERE k='monitor_key'")
