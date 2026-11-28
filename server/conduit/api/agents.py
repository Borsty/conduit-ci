"""Agents claim queued runs; API tokens are managed by admins."""
from .. import accounts
from ..runs import claim_next
from ..store import rows, write
from ..web import Reply, created, route


@route("POST", "/agent/claim", by="token")
def claim(req):
    return claim_next(f"{req.name}@{str(req.body().get('host', ''))[:64]}") or Reply(200, None)


@route("GET", "/agents")
def list_agents(req):
    return rows("SELECT name, created, last_used FROM tokens ORDER BY name")


@route("POST", "/tokens", role="admin", by="user")
def create_token(req):
    name = accounts.require_name(str(req.body().get("name", "")).strip())
    return created({"name": name, "token": accounts.new_token(name)})


@route("DELETE", "/tokens/(?P<name>[A-Za-z0-9_.-]{1,64})", role="admin", by="user")
def delete_token(req, name):
    write("DELETE FROM tokens WHERE name=?", (name,))


@route("GET", "/agent/queue", by="token")
def queue(req):
    """For provisioners: how many runs wait and how many are being worked on."""
    counts = dict.fromkeys(("queued", "starting", "running"), 0)
    for r in rows("SELECT status, COUNT(*) AS n FROM runs WHERE status IN ('queued','starting','running') GROUP BY status"):
        counts[r["status"]] = r["n"]
    return counts
