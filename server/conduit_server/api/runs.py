"""Runs: list, report, trigger, events, live stream, approvals, cancel."""
import json
import os
import re

from .. import artifacts, audit, metrics, runs, views
from ..inputs import clean_meta, clean_params, clean_steps
from .. import params as P
from ..store import get_run, one, write
from ..web import File, Reply, Stream, created, route

TRIGGER_DEPTH = int(os.environ.get("CONDUIT_TRIGGER_DEPTH", 3) or 3)
RUN = "/runs/(?P<rid>[a-f0-9]{12})"


@route("GET", "/runs")
def list_runs(req):
    q = req.q
    return views.runs(q.get("pipeline"), q.get("ws"), q.get("parent"), int(q.get("limit", 50)))


@route("POST", "/runs")   # a local runner (--report) announces a run
def report_run(req):
    b = req.body()
    pl = str(b.get("pipeline", "unnamed"))[:64]
    meta = {**clean_meta(b.get("meta")), "by": req.name}
    rid = runs.new_run(None, pl, "local" if req.kind == "token" else "ui", meta, runs.ws_of_pipeline(pl),
                       json.dumps(clean_steps(b.get("steps"))))
    return created({"id": rid})


def _check_chain(parent: str, job: str):
    """Gate against trigger loops: at most TRIGGER_DEPTH levels, and no job twice in one chain."""
    depth, rid = 0, parent
    while rid:
        r = one("SELECT job, meta FROM runs WHERE id=?", (rid,))
        if not r:
            break
        depth += 1
        if r["job"] == job:
            raise ValueError("trigger loop: this job already ran earlier in the same chain")
        if depth >= TRIGGER_DEPTH:
            raise ValueError(f"trigger chain deeper than {TRIGGER_DEPTH} (CONDUIT_TRIGGER_DEPTH)")
        rid = json.loads(r["meta"] or "{}").get("parent")


@route("POST", "/trigger")   # release pipelines: ctx.trigger("service", params=…)
def trigger(req):
    b = req.body()
    j = one("SELECT * FROM jobs WHERE name=?", (str(b.get("job", "")),))
    if not j:
        raise KeyError(b.get("job"))
    meta = {"by": req.name, "ref": j["ref"], "params": clean_params(b.get("params"))}
    if re.fullmatch(r"[a-f0-9]{12}", str(b.get("parent", ""))):
        _check_chain(b["parent"], j["id"])
        meta["parent"] = b["parent"]
    source = "release" if meta.get("parent") else req.kind
    return created({"id": runs.new_run(j["id"], j["name"], source, meta, j["workspace"])})


@route("GET", RUN)
def show_run(req, rid):
    return get_run(rid)


@route("GET", RUN + "/stream")
def stream_run(req, rid):
    get_run(rid)   # 404 now; the generator is lazy and would fail after the headers
    return Stream(runs.stream_frames(rid, int(req.headers.get("Last-Event-ID") or req.q.get("after") or 0)))


@route("GET", RUN + "/events")
def list_events(req, rid):
    return runs.events_after(rid, int(req.q.get("after", 0)))


@route("POST", RUN + "/events")
def post_events(req, rid):
    b = req.body()
    r = one("SELECT status, agent, attempt FROM runs WHERE id=?", (rid,))
    if not r:
        raise KeyError(rid)
    if req.q.get("attempt", "").isdigit() and int(req.q["attempt"]) != (r["attempt"] or 1):
        return {"cancel": True}   # a lost agent came back after its run was re-queued: the new attempt owns it
    if r["agent"]:
        metrics.agent_seen(r["agent"])
    if r["status"] in runs.DONE:   # e.g. marked failed as "agent lost": the late agent must not rewrite history
        return {"cancel": True}
    if b.get("steps"):   # the agent reports the steps after cloning
        runs.set_steps(rid, clean_steps(b["steps"]), clean_meta(b.get("meta")))
    if isinstance(b.get("params"), list):   # parameters declared in the pipeline file become the job's Build form
        job = one("SELECT job FROM runs WHERE id=?", (rid,))["job"]
        if job:
            write("UPDATE jobs SET pipe_params=? WHERE id=?", (json.dumps(P.clean_defs(b["params"])), job))
    runs.apply_events(rid, b.get("events", []))
    return {"cancel": runs.cancel_requested(rid)}   # the agent aborts the run when this is true


@route("GET", RUN + "/approvals")
def list_approvals(req, rid):
    return runs.approvals(rid)


@route("GET", RUN + "/approvals/(?P<step>[A-Za-z0-9_.-]{1,64})")
def show_approval(req, rid, step):
    return runs.approval(rid, step)


@route("POST", RUN + "/approvals/(?P<step>[A-Za-z0-9_.-]{1,64})", by="user")   # only humans approve, tokens never
def decide_approval(req, rid, step):
    ok = bool(req.body().get("ok"))
    runs.decide(rid, step, ok, req.name)
    audit.log(req.name, "approval." + ("approved" if ok else "rejected"), f"{rid}/{step}", "")


@route("GET", RUN + "/promote")
def promote_targets(req, rid):
    return runs.promotable(rid)


@route("POST", RUN + "/promote", by="user")   # humans only: promotion is the entry point to guarded pipelines
def promote(req, rid):
    b = req.body()
    new = runs.promote(rid, str(b.get("job") or ""), b.get("artifact"), req.name)
    audit.log(req.name, "run.promote", f"{rid} -> {new}", f"job={b.get('job')} artifact={b.get('artifact')}")
    return created({"id": new})


@route("POST", RUN + "/rerun", by="user")
def rerun(req, rid):
    return created({"id": runs.rerun(rid, req.name)})


@route("POST", RUN + "/cancel", by="user")
def cancel_run(req, rid):
    if not runs.cancel(rid, req.name):
        raise ValueError("run is already finished")


@route("PUT", RUN + "/artifacts")   # the runner uploads a file: ?step=&name=<relative path>, body = the bytes
def upload_artifact(req, rid):
    return created(artifacts.upload(req, rid, req.q.get("step", ""), req.q.get("name", "")))


@route("GET", RUN + "/artifacts")
def list_artifacts(req, rid):
    get_run(rid)
    return artifacts.listing(rid)


@route("GET", RUN + r"/artifacts/(?P<aid>\d{1,12})")
def download_artifact(req, rid, aid):
    a = artifacts.find(rid, int(aid))
    path, temp = artifacts.local_path(a)
    return File(path, a["name"], temp=temp)


@route("GET", RUN + "/tests")
def run_tests(req, rid):
    get_run(rid)
    return runs.tests(rid)


@route("GET", "/pipelines/(?P<name>[A-Za-z0-9_.-]{1,64})/tests")   # trend: totals of the last runs
def pipeline_tests(req, name):
    return runs.test_trend(name, min(100, int(req.q.get("limit", 30))))


@route("GET", "/pipelines/(?P<name>[A-Za-z0-9_.-]{1,64})/flaky")
def pipeline_flaky(req, name):
    return runs.flaky_tests(name, max(2, min(100, int(req.q.get("limit", 30)))))


@route("GET", "/pipelines/(?P<name>[A-Za-z0-9_.-]{1,64})/steptimes")   # ETA: median step durations
def pipeline_steptimes(req, name):
    return runs.step_times(name, max(1, min(50, int(req.q.get("limit", 10)))))


@route("GET", "/search/logs")
def search_logs(req):
    q = (req.q.get("q") or "").strip()
    if not 3 <= len(q) <= 200:
        return Reply(400, {"error": "search text: 3 to 200 characters"})
    return runs.search_logs(q, req.q.get("pipeline") or None, req.q.get("ws") or None,
                            max(1, min(200, int(req.q.get("limit", 50)))))
