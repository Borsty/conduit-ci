"""Read models for the UI pages and the MCP tools (no writes)."""
from __future__ import annotations

import json
import time

from .runs import ws_of_pipeline
from .store import db, one, rows, run_row, visible_workspaces

ACTIVE = "('queued','starting','running')"


def _last_run(job_id: str):
    return one("SELECT * FROM runs WHERE job=? ORDER BY created DESC LIMIT 1", (job_id,))


def workspaces() -> list[dict]:
    """Each workspace with its pipelines (and their last run) and counters."""
    out = []
    for w in visible_workspaces():
        name = w["name"]
        jobs = []
        for j in db().execute("SELECT id, name, tags FROM jobs WHERE workspace=? ORDER BY name", (name,)):
            last = one("SELECT id, status, number, created, meta FROM runs WHERE job=? ORDER BY created DESC LIMIT 1",
                       (j["id"],))
            jobs.append({"id": j["id"], "name": j["name"], "tags": json.loads(j["tags"] or "[]"),
                         "last": ({**dict(last), "meta": json.loads(last["meta"] or "{}")} if last else None)})
        out.append({**dict(w), "jobs": jobs,
                    "clusters": one("SELECT COUNT(*) FROM clusters WHERE workspace=?", (name,))[0],
                    "secrets": one("SELECT COUNT(*) FROM secrets WHERE name LIKE ?", (name + "/%",))[0],
                    "running": one(f"SELECT COUNT(*) FROM runs WHERE workspace=? AND status IN {ACTIVE}", (name,))[0]})
    return out


def jobs(ws: str = "") -> list[dict]:
    out = rows("SELECT * FROM jobs WHERE ?='' OR workspace=? ORDER BY name", (ws, ws))
    for j in out:
        j["folder"], j["tags"] = j.get("folder") or "", json.loads(j.get("tags") or "[]")
        j["hook"] = bool(j.get("hook"))   # never the stored (encrypted) secret
        j["labels"] = json.loads(j.get("labels") or "[]")
        j["params"] = json.loads(j.get("params") or "[]")
        j["pipe_params"] = json.loads(j.get("pipe_params") or "[]")   # declared in the pipeline file (p.param)
        if j.get("branches"):   # multibranch: newest run per branch
            j["branch_runs"] = [run_row(r) for r in rows(
                "SELECT * FROM runs WHERE id IN (SELECT id FROM (SELECT id, ROW_NUMBER() OVER (PARTITION BY "
                "json_extract(meta,'$.ref') ORDER BY number DESC) AS k FROM runs WHERE job=?) WHERE k=1) "
                "ORDER BY created DESC LIMIT 50", (j["id"],))]
            j["known_branches"] = [r["branch"] for r in rows("SELECT branch FROM job_branches WHERE job=? ORDER BY branch", (j["id"],))]
        last = _last_run(j["id"])
        j["last"] = run_row(last) if last else None
    return out


def runs(pipeline=None, ws=None, parent=None, limit=50) -> list[dict]:
    filters = {"pipeline=?": pipeline, "workspace=?": ws, "json_extract(meta,'$.parent')=?": parent}
    conds = [(c, v) for c, v in filters.items() if v]
    where = (" WHERE " + " AND ".join(c for c, _ in conds)) if conds else ""
    found = db().execute(f"SELECT * FROM runs{where} ORDER BY created DESC LIMIT ?",
                         (*(v for _, v in conds), min(int(limit), 200))).fetchall()
    return [run_row(r) for r in found]


def monitor(ws=None) -> dict:
    """Per flagged pipeline: last run (with steps), history, typical duration. No logs, no secrets."""
    out = []
    for (pl,) in db().execute(   # flags of deleted pipelines (no job, no runs) are left out
            "SELECT pipeline FROM monitor m WHERE EXISTS (SELECT 1 FROM jobs WHERE name=m.pipeline) "
            "OR EXISTS (SELECT 1 FROM runs WHERE pipeline=m.pipeline) ORDER BY pipeline").fetchall():
        if ws and ws_of_pipeline(pl) != ws:
            continue
        recent = [run_row(r) for r in db().execute(
            "SELECT * FROM runs WHERE pipeline=? ORDER BY created DESC LIMIT 12", (pl,))]
        durations = sorted(r["finished"] - r["started"] for r in recent
                           if r["status"] == "success" and r["started"] and r["finished"])
        last = recent[0] if recent else None
        if last:
            last = {k: last[k] for k in ("id", "number", "status", "waiting", "created", "started", "finished", "steps", "source")} | {
                "meta": {k: last["meta"].get(k, "") for k in ("branch", "commit", "message", "by", "route", "parent")}}
        out.append({"pipeline": pl, "last": last, "history": [r["status"] for r in recent],
                    "typical": durations[len(durations) // 2] if durations else None})
    return {"now": time.time(), "pipelines": out}


def deployments(ws=None) -> dict:
    """Built images (last 50) and per Nomad cluster: last reported live state + latest CI deploy per job."""
    ws = ws or ""
    artifacts = rows("SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run WHERE a.kind<>'file' AND (?='' OR r.workspace=?) "
                     "ORDER BY a.t DESC LIMIT 50", (ws, ws))
    clusters = []
    for c in db().execute("SELECT * FROM clusters WHERE ?='' OR workspace=? ORDER BY name", (ws, ws)):
        latest = {}
        for d in db().execute("SELECT * FROM deployments WHERE cluster=? ORDER BY t DESC LIMIT 200", (c["name"],)):
            latest.setdefault(f'{d["namespace"]}/{d["job"]}', dict(d))
        clusters.append({"name": c["name"], "addr_secret": c["addr_secret"], "token_secret": c["token_secret"],
                         "props": json.loads(c["props"] or "{}"),
                         "reported": c["reported"], "reporter": c["reporter"], "workspace": c["workspace"],
                         "status": json.loads(c["status"]) if c["status"] else None, "deploys": list(latest.values())})
    return {"now": time.time(), "artifacts": artifacts, "clusters": clusters}


def cluster_jobs() -> list[dict]:
    """Work order for agents started with --nomad: every cluster with the jobs CI has deployed there."""
    out = []
    for c in db().execute("SELECT name, addr_secret, token_secret, workspace FROM clusters ORDER BY name"):
        jobs = sorted({(d["namespace"], d["job"]) for d in db().execute(
            "SELECT DISTINCT namespace, job FROM deployments WHERE cluster=?", (c["name"],))})
        out.append({**dict(c), "jobs": [{"namespace": n, "job": j} for n, j in jobs]})
    return out
