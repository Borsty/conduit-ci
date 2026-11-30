"""Jobs: pipelines the server starts (repository, ref, file)."""
import json
import re
import time
import uuid

from .. import accounts, params as P, scm, views
from ..inputs import branch_ok, clean_branches, clean_secret_name, clean_folder, clean_params, clean_tags, clean_ws
from ..runs import new_run
from ..settings import NAME_RE
from ..store import db, one, write
from ..web import Reply, created, route

JOB = "/jobs/(?P<jid>[a-f0-9]{12})"


def _limit(v) -> int | None:   # max. parallel runs: empty/0 = no limit
    try:
        n = int(v or 0)
    except (TypeError, ValueError):
        raise ValueError("max. parallel runs must be a number")
    if not 0 <= n <= 1000:
        raise ValueError("max. parallel runs: 0 to 1000")
    return n or None


def _flag(v) -> int:   # JSON true/1 or the form's "1"/"0"
    return int(v is True or str(v).lower() in ("1", "true", "on"))


def _job(jid):
    j = one("SELECT * FROM jobs WHERE id=?", (jid,))
    if not j:
        raise KeyError(jid)
    return j


@route("GET", "/jobs")
def list_jobs(req):
    return views.jobs(req.q.get("ws", ""))


def _promote(v) -> str | None:
    """Pipeline globs a job accepts promotions from ("shop-*, app"); set = the job only starts by promotion."""
    v = v.split(",") if isinstance(v, str) else (v or [])
    globs = [str(g).strip()[:100] for g in v if str(g).strip()][:20]
    for g in globs:
        if not re.fullmatch(r"[A-Za-z0-9_.*?\[\]-]+", g):
            raise ValueError(f"promote from: {g!r} is not a pipeline name or glob")
    return json.dumps(globs) if globs else None


@route("POST", "/jobs", by="user")
def create_job(req):
    b = req.body()
    name = str(b.get("name", "")).strip()
    if not NAME_RE.match(name) or not b.get("repo"):
        raise ValueError("name (A-Z, 0-9, _.-) and repository required")
    jid = uuid.uuid4().hex[:12]
    write("INSERT INTO jobs (id,name,repo,ref,file,created,folder,tags,workspace,poll,labels,max_parallel,params,git_secret,branches,promote_from) "
          "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
          (jid, name, str(b["repo"])[:500], str(b.get("ref") or "main")[:100], str(b.get("file") or "pipeline.py")[:200],
           time.time(), clean_folder(b.get("folder")), json.dumps(clean_tags(b.get("tags"))), clean_ws(b.get("workspace")),
           _flag(b.get("poll")), json.dumps(clean_tags(b.get("labels"))), _limit(b.get("max_parallel")),
           json.dumps(P.clean_defs(b.get("params"))), clean_secret_name(b.get("git_secret")),
           clean_branches(b.get("branches")), _promote(b.get("promote_from"))))
    return created({"id": jid})


@route("POST", JOB + "/trigger")   # users; tokens only for the pipelines in their trigger scope
def run_job(req, jid):
    j = _job(jid)
    if req.kind == "token" and not accounts.scope_allows(req.trigger, j["name"]):
        return Reply(403, {"error": f"token may not start {j['name']!r} (trigger scope: {req.trigger})"})
    b = req.body()
    params, ref = clean_params(b.get("params")), str(b.get("ref") or j["ref"]).strip()
    if not branch_ok(j, ref):
        raise ValueError(f"branch {ref!r} is not built by this job" + (f" (filter {j['branches']})" if j["branches"] else ""))
    by = req.name if req.is_user else f"{req.name} (token)"
    meta = {"by": by, "ref": ref} | ({"params": params} if params else {})
    return created({"id": new_run(jid, j["name"], "ui" if req.is_user else "api", meta, j["workspace"] or "default")})


@route("POST", JOB + "/scan", by="user")
def scan_job(req, jid):
    """A run that only loads the pipeline file and reports its steps and parameters, nothing is executed."""
    j = _job(jid)
    ref = str(req.body().get("ref") or j["ref"]).strip()
    if not branch_ok(j, ref):
        raise ValueError(f"branch {ref!r} is not built by this job")
    return created({"id": new_run(jid, j["name"], "scan", {"by": req.name, "ref": ref, "scan": True}, j["workspace"] or "default")})


@route("GET", JOB + "/branches")
def job_branches(req, jid):
    """Branches a multibranch job can build: live from the remote (HTTPS), else the ones the poller remembered."""
    from .. import poller
    j = _job(jid)
    live = None
    try:
        live = poller.remote_heads(j["repo"], 10, poller.git_token(j))
    except Exception:   # unreachable remote, bad token: fall back to what is known
        pass
    names = list(live) if live is not None else [r["branch"] for r in db().execute("SELECT branch FROM job_branches WHERE job=?", (jid,))]
    return {"branches": sorted(b for b in names if branch_ok(j, b)), "live": live is not None}


@route("GET", JOB + "/params")
def job_params(req, jid):
    """Parameter definitions with the values their defaults would get now (for the Build form)."""
    j = _job(jid)
    defs = P.effective(j["params"], j["pipe_params"])
    c = db()
    number = c.execute("SELECT COALESCE(MAX(number),0)+1 FROM runs WHERE pipeline=?", (j["name"],)).fetchone()[0]
    ref = req.q.get("ref") or j["ref"]
    if not branch_ok(j, ref):
        raise ValueError(f"branch {ref!r} is not built by this job")
    ctx = P.context(c, j["name"], ref, number)
    out = []
    for d in defs:
        try:
            v = P.render(d["default"], ctx)
        except ValueError:
            v = ""
        out.append(d | {"value": v})
    return {"params": out, "next": number}


@route("DELETE", JOB, by="user")
def delete_job(req, jid):
    j = _job(jid)
    write("DELETE FROM jobs WHERE id=?", (jid,))
    write("DELETE FROM job_branches WHERE job=?", (jid,))
    write("DELETE FROM monitor WHERE pipeline=? AND pipeline NOT IN (SELECT name FROM jobs)", (j["name"],))   # no orphaned monitor tile


@route("PATCH", JOB, by="user")   # folder, tags, source (the name stays: runs refer to it)
def update_job(req, jid):
    j, b = _job(jid), req.body()
    repo = str(b.get("repo", j["repo"]))
    if not repo.strip():
        raise ValueError("repository required")
    ws = clean_ws(b.get("workspace", j["workspace"]))
    labels = json.dumps(clean_tags(b.get("labels", json.loads(j["labels"] or "[]"))))
    limit = _limit(b.get("max_parallel", j["max_parallel"]))
    defs = json.dumps(P.clean_defs(b["params"])) if "params" in b else j["params"]
    write("UPDATE jobs SET folder=?, tags=?, repo=?, ref=?, file=?, workspace=?, poll=?, labels=?, max_parallel=?, params=?, git_secret=?, "
          "branches=?, promote_from=? WHERE id=?",
          (clean_folder(b.get("folder", j["folder"])), json.dumps(clean_tags(b.get("tags", json.loads(j["tags"] or "[]")))),
           repo[:500], str(b.get("ref") or j["ref"])[:100], str(b.get("file") or j["file"])[:200], ws,
           _flag(b.get("poll", j["poll"])), labels, limit, defs,
           clean_secret_name(b.get("git_secret", j["git_secret"])), clean_branches(b.get("branches", j["branches"])),
           _promote(b["promote_from"]) if "promote_from" in b else j["promote_from"], jid))
    write("UPDATE runs SET workspace=? WHERE job=?", (ws, jid))


# ---------- GitHub webhook (gates: scm.github_push) ----------
@route("POST", "/hooks/github/(?P<jid>[a-f0-9]{12})", public=True)
def github_hook(req, jid):
    j = one("SELECT * FROM jobs WHERE id=?", (jid,))
    try:
        meta = scm.github_push(dict(j) if j else None, req.headers, req.raw())
    except scm.Refused as e:
        return Reply(e.code, {"result": e.why})
    rid = new_run(jid, j["name"], "webhook", meta, j["workspace"] or "default")
    print(f"webhook {j['name']}: {meta['commit']} by {meta['by']}, Run {rid}", flush=True)
    return created({"result": "queued", "id": rid})


@route("POST", JOB + "/hook", role="admin", by="user")   # new or rotated secret, shown once
def new_hook(req, jid):
    _job(jid)
    return created({"url": f"/hooks/github/{jid}", "secret": scm.new_hook_secret(jid)})


@route("DELETE", JOB + "/hook", role="admin", by="user")
def drop_hook(req, jid):
    _job(jid)
    scm.drop_hook(jid)
