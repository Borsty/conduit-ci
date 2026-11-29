"""Agents claim queued runs; API tokens are managed by admins."""
from .. import accounts, audit
from ..inputs import clean_tags
from ..runs import agent_frames, claim_next, ready_count
from ..store import rows, write
from .. import metrics
from ..web import Reply, Stream, created, route


def agent_id(req, host) -> str:
    return f"{req.name}@{str(host or '')[:64]}"


@route("POST", "/agent/claim", by="token")
def claim(req):
    b = req.body()
    agent = agent_id(req, b.get("host"))
    metrics.agent_seen(agent)
    return claim_next(agent, clean_tags(b.get("labels"))) or Reply(200, None)


@route("GET", "/agent/stream", by="token")
def stream(req):
    """Live channel to the agent (SSE): new jobs, aborts. Agents fall back to polling when it is unavailable."""
    agent = agent_id(req, req.q.get("host"))

    def frames():
        metrics.agent_stream(agent, 1)
        try:
            yield from agent_frames(agent)
        finally:
            metrics.agent_stream(agent, -1)
    return Stream(frames())


@route("GET", "/agents")
def list_agents(req):
    return rows("SELECT name, created, last_used, COALESCE(secrets,'*') AS secrets, COALESCE(trigger,'-') AS trigger "
                "FROM tokens ORDER BY name")


@route("POST", "/tokens", role="admin", by="user")
def create_token(req):
    b = req.body()
    name = accounts.require_name(str(b.get("name", "")).strip())
    scope = accounts.clean_scope(b.get("secrets"))
    trigger = accounts.clean_trigger(b.get("trigger"))
    token = accounts.new_token(name, scope, trigger)
    audit.log(req.name, "token.create", name, f"secrets={scope} trigger={trigger}")
    return created({"name": name, "token": token, "secrets": scope, "trigger": trigger})


@route("DELETE", "/tokens/(?P<name>[A-Za-z0-9_.-]{1,64})", role="admin", by="user")
def delete_token(req, name):
    if write("DELETE FROM tokens WHERE name=?", (name,)).rowcount:
        audit.log(req.name, "token.delete", name)


@route("GET", "/agent/queue", by="token")
def queue(req):
    """For provisioners: how many runs wait and how many are being worked on."""
    counts = dict.fromkeys(("queued", "starting", "running"), 0)
    for r in rows("SELECT status, COUNT(*) AS n FROM runs WHERE status IN ('queued','starting','running') GROUP BY status"):
        counts[r["status"]] = r["n"]
    counts["ready"] = ready_count()   # queued runs within the concurrency limits
    return counts
