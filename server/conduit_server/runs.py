"""Runs: creation, the agent queue, event ingestion, approvals and the live stream (SSE frames)."""
from __future__ import annotations

import fnmatch
import json
import os
import sys
import threading
import time
import uuid
from typing import Iterator

from . import artifacts, params as P
from .store import db, get_run, one, rows, run_row, transaction, wait_for_change, write

DONE = ("success", "failed", "cancelled")
EVENT_PAGE = 2000
MAX_EVENTS = 5000
KEEPALIVE = 15


def ws_of_pipeline(pl: str) -> str:
    r = one("SELECT workspace FROM jobs WHERE name=?", (pl,))
    return r["workspace"] if r and r["workspace"] else "default"


REQUEUE_MAX = max(1, int(os.environ.get("CONDUIT_REQUEUE_MAX", 2) or 2))
MAX_RUNS = int(os.environ.get("CONDUIT_MAX_RUNS", 0) or 0)   # runs at once over all agents, 0 = no limit
ACTIVE = "('starting','running')"


def new_run(job, pipeline, source, meta, ws, steps="[]") -> str:
    rid = uuid.uuid4().hex[:12]
    with transaction() as c:
        number = c.execute("SELECT COALESCE(MAX(number),0)+1 FROM runs WHERE pipeline=?", (pipeline,)).fetchone()[0]
        row = c.execute("SELECT params, pipe_params, promote_from FROM jobs WHERE id=?", (job,)).fetchone() if job else None
        if row and json.loads(row[2] or "[]") and not meta.get("promoted_from") and not meta.get("scan"):
            raise ValueError(f"{pipeline} only starts by promotion of a green run (Promote on the source run)")
        defs = P.effective(row[0], row[1]) if row and not meta.get("scan") else []
        if defs:   # build parameters: defaults (placeholders) filled here, so every trigger source gets them
            ctx = P.context(c, pipeline, meta.get("ref") or "", number)
            meta = {**meta, "params": P.resolve(defs, meta.get("params") or {}, ctx)}
            if not meta["params"]:
                del meta["params"]
        c.execute("INSERT INTO runs (id,job,pipeline,status,source,steps,meta,created,number,workspace) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (rid, job, pipeline, "queued", source, steps, json.dumps(meta), time.time(), number, ws))
    return rid


def rerun(rid: str, by: str) -> str:
    """New run of a failed/cancelled run that skips the steps that passed: same commit, params and ctx.vars (as of
    the last passed step), and the files those steps uploaded."""
    old = get_run(rid)
    if old["status"] not in ("failed", "cancelled"):
        raise ValueError("only failed or cancelled runs can be re-run from the failed step")
    if not old["job"] or not one("SELECT 1 FROM jobs WHERE id=?", (old["job"],)):
        raise ValueError("run has no job (started from the command line)")
    passed = [s["name"] for s in old["steps"] if s.get("status") == "success"]
    if not passed:
        raise ValueError("no step passed: use Build")
    last = one("SELECT data FROM events WHERE run=? AND kind='step_end' AND data LIKE '%\"vars\"%' "
               "ORDER BY seq DESC LIMIT 1", (rid,))
    vars_ = (json.loads(last["data"]).get("vars") if last else None) or {}
    om = old["meta"]
    meta = {"by": by, "ref": om.get("ref"), "rerun_of": rid, "rerun_number": old["number"], "skip": passed,
            **{k: om[k] for k in ("params", "sha", "branch", "promoted_from") if om.get(k)}, **({"vars": vars_} if vars_ else {})}
    new = new_run(old["job"], old["pipeline"], "rerun", meta, old["workspace"] or "default")
    artifacts.copy(rid, new, passed)
    return new


def cancel(rid: str, by: str) -> str | None:
    """Queued runs end at once. Starting/running ones belong to their agent: they get a request the agent reads
    from its next events POST (it stops the containers and reports 'cancelled'). Returns the resulting state."""
    if write("UPDATE runs SET status='cancelled', finished=? WHERE id=? AND status='queued'", (time.time(), rid)).rowcount:
        return "cancelled"
    if write("UPDATE runs SET cancel_req=? WHERE id=? AND status IN ('starting','running')", (by or "?", rid)).rowcount:
        return "cancelling"
    return None


def cancel_requested(rid: str) -> bool:
    r = one("SELECT cancel_req FROM runs WHERE id=?", (rid,))
    return bool(r and r["cancel_req"])


def claim_next(agent: str, labels=()) -> dict | None:
    """Hands the oldest queued run whose job labels the agent all has (no labels: any agent), within the limits:
    ``CONDUIT_MAX_RUNS`` over all runs and the job's ``max_parallel``. Runs over a limit stay queued, in order."""
    have = set(labels or ())
    with transaction() as c:
        r = None
        if MAX_RUNS and c.execute(f"SELECT COUNT(*) FROM runs WHERE status IN {ACTIVE}").fetchone()[0] >= MAX_RUNS:
            return None
        busy = {x[0]: x[1] for x in c.execute(f"SELECT job, COUNT(*) FROM runs WHERE status IN {ACTIVE} GROUP BY job")}
        for q in c.execute("SELECT r.id, r.job, r.number, r.meta, r.workspace, r.attempt, j.repo, j.ref, j.file, j.labels, j.git_secret, "
                           "j.max_parallel FROM runs r JOIN jobs j ON j.id=r.job WHERE r.status='queued' "
                           "ORDER BY r.created LIMIT 200"):
            if q["max_parallel"] and busy.get(q["job"], 0) >= q["max_parallel"]:
                continue
            if set(json.loads(q["labels"] or "[]")) <= have:
                r = q
                break
        if r:
            c.execute("UPDATE runs SET status='starting', agent=?, seen=? WHERE id=?", (agent, time.time(), r["id"]))
    if not r:
        return None
    m = json.loads(r["meta"] or "{}")
    return {"run": r["id"], "number": r["number"], "repo": r["repo"], "ref": m.get("ref") or r["ref"], "file": r["file"], "workspace": r["workspace"],
            "params": m.get("params") or {}, "attempt": r["attempt"] or 1, **({"scan": True} if m.get("scan") else {}),
            **({"git_secret": r["git_secret"]} if r["git_secret"] else {}),
            **({"skip": m["skip"], "rerun_number": m.get("rerun_number"), "vars": m.get("vars") or {}} if m.get("skip") else {}),
            **({"sha": m["sha"]} if m.get("sha") and m.get("rerun_of") else {}),
            **({"promotion": m["promoted_from"]} if m.get("promoted_from") else {})}


def queue_counts() -> dict:
    """{queued, starting, running, ready}: what provisioners (and the server's own on-demand dispatch) go by."""
    counts = dict.fromkeys(("queued", "starting", "running"), 0)
    for r in rows("SELECT status, COUNT(*) AS n FROM runs WHERE status IN ('queued','starting','running') GROUP BY status"):
        counts[r["status"]] = r["n"]
    counts["ready"] = ready_count()   # queued runs within the concurrency limits
    return counts


def ready_count() -> int:
    """Queued runs the limits would hand out now (what a provisioner should start agents for)."""
    busy = {r["job"]: r["n"] for r in rows(f"SELECT job, COUNT(*) n FROM runs WHERE status IN {ACTIVE} GROUP BY job")}
    room = {}
    n = 0
    for q in rows("SELECT r.job, j.max_parallel FROM runs r JOIN jobs j ON j.id=r.job WHERE r.status='queued'"):
        left = room.setdefault(q["job"], (q["max_parallel"] - busy.get(q["job"], 0)) if q["max_parallel"] else 10 ** 9)
        if left > 0:
            room[q["job"]] -= 1
            n += 1
    if MAX_RUNS:
        n = min(n, max(0, MAX_RUNS - sum(busy.values())))
    return n


def set_steps(rid: str, steps: list[dict], meta: dict):
    """The agent reports the steps after cloning."""
    r = one("SELECT meta FROM runs WHERE id=?", (rid,))
    merged = {**json.loads(r["meta"] or "{}"), **meta}
    write("UPDATE runs SET steps=?, meta=? WHERE id=?", (json.dumps(steps), json.dumps(merged), rid))


def events_after(rid: str, after: int) -> list[dict]:
    found = db().execute("SELECT seq, data FROM events WHERE run=? AND seq>? ORDER BY seq LIMIT ?",
                         (rid, after, EVENT_PAGE)).fetchall()
    return [{"seq": r["seq"], **json.loads(r["data"])} for r in found]


def tests(rid: str) -> list[dict]:
    return [{**t, "cases": json.loads(t["cases"] or "[]")} for t in
            rows("SELECT step, label, total, passed, failed, errors, skipped, time, cases FROM tests WHERE run=? "
                 "ORDER BY id", (rid,))]


def test_trend(pipeline: str, limit=30) -> list[dict]:
    """Totals per run of the last ``limit`` runs of a pipeline that reported tests (oldest first)."""
    return rows("SELECT * FROM (SELECT run, number, SUM(total) total, SUM(passed) passed, SUM(failed) failed, "
                "SUM(errors) errors, SUM(skipped) skipped, SUM(time) time, MAX(t) t FROM tests WHERE pipeline=? "
                "GROUP BY run ORDER BY number DESC LIMIT ?) ORDER BY number", (pipeline, limit))


def step_times(pipeline: str, limit=10) -> dict:
    """Median duration of each step over the pipeline's last ``limit`` successful runs (for the ETA), and of the run."""
    steps, total = {}, []
    for r in rows("SELECT steps, started, finished FROM runs WHERE pipeline=? AND status='success' "
                  "ORDER BY number DESC LIMIT ?", (pipeline, limit)):
        if r["started"] and r["finished"]:
            total.append(r["finished"] - r["started"])
        for s in json.loads(r["steps"] or "[]"):
            if s.get("status") == "success" and s.get("duration"):   # 0 = restored by a re-run
                steps.setdefault(s["name"], []).append(s["duration"])

    def med(v):
        v = sorted(v)
        return round(v[len(v) // 2] if len(v) % 2 else (v[len(v) // 2 - 1] + v[len(v) // 2]) / 2, 1)
    return {"runs": len(total), "total": med(total) if total else None,
            "steps": {k: {"median": med(v), "max": round(max(v), 1), "n": len(v)} for k, v in steps.items()}}


def flaky_tests(pipeline: str, limit=30) -> list[dict]:
    """Cases that both failed and passed within the last ``limit`` runs that reported tests. A case counts as
    passed in a run whose report with the same label does not list it as failed (older runs stored only non-passed). Flaky: the
    result changed at least twice, or it failed and passed on the same commit."""
    reps = rows("SELECT t.run, t.number, t.label, t.step, t.cases, r.meta FROM tests t JOIN runs r ON r.id=t.run "
                "WHERE t.pipeline=? AND t.number IN (SELECT DISTINCT number FROM tests WHERE pipeline=? "
                "ORDER BY number DESC LIMIT ?) ORDER BY t.number", (pipeline, pipeline, limit))
    runs_of, bad, sha, info = {}, {}, {}, {}   # label -> [numbers]; (number, key) -> message; number -> sha
    for r in reps:
        label = r["label"] or r["step"] or ""
        runs_of.setdefault(label, []).append(r["number"])
        sha[r["number"]] = (json.loads(r["meta"] or "{}")).get("sha")
        for c in json.loads(r["cases"] or "[]"):
            if c.get("status") in ("failed", "error"):
                key = (label, c.get("classname") or "", c.get("name") or "?")
                bad[(r["number"], key)] = c.get("message") or ""
                info[key] = r["run"]
    out = []
    for key, last_run in info.items():
        seq = [(n, (n, key) in bad) for n in sorted(set(runs_of[key[0]]))]
        flips = sum(1 for a, b in zip(seq, seq[1:]) if a[1] != b[1])
        fails = sum(1 for _, f in seq if f)
        failed_shas = {sha[n] for n, f in seq if f and sha.get(n)}
        same = any(not f and sha.get(n) in failed_shas for n, f in seq)
        if fails < len(seq) and (flips >= 2 or same):
            last_fail = max(n for n, f in seq if f)
            out.append({"label": key[0], "classname": key[1], "name": key[2], "runs": len(seq), "fails": fails,
                        "flips": flips, "same_commit": same, "last_failed": last_fail, "last_failed_run": last_run,
                        "message": bad[(last_fail, key)][:300], "failing_now": seq[-1][1]})
    return sorted(out, key=lambda x: (-x["flips"], -x["fails"]))


def search_logs(q: str, pipeline: str | None = None, ws: str | None = None, limit=50, scan_runs=500) -> list[dict]:
    """Log lines containing ``q`` (case-insensitive for ASCII) in the newest ``scan_runs`` runs, newest first."""
    pat = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    conds, args = ["1=1"], []
    if pipeline:
        conds.append("pipeline=?"), args.append(pipeline)
    if ws:
        conds.append("workspace=?"), args.append(ws)
    found = rows("SELECT e.run, e.step, e.t, json_extract(e.data,'$.text') AS text, r.pipeline, r.number, r.status "
                 "FROM events e JOIN runs r ON r.id=e.run WHERE e.kind='log' AND e.run IN "
                 f"(SELECT id FROM runs WHERE {' AND '.join(conds)} ORDER BY created DESC LIMIT ?) "
                 "AND json_extract(e.data,'$.text') LIKE ? ESCAPE '\\' ORDER BY e.seq DESC LIMIT ?",
                 (*args, scan_runs, pat, limit))
    for f in found:
        f["text"] = (f["text"] or "")[:500]
    return found


def ws_policy(ws: str | None) -> dict:
    """Approval policy of a workspace: approvers (names, role:X, group:X; empty = any non-viewer) and whether
    pipelines may approve themselves (auto_approve; unset = only when there are no approvers)."""
    w = one("SELECT approvers, auto_approve FROM workspaces WHERE name=?", (ws or "default",))
    ap = json.loads((w and w["approvers"]) or "[]")
    aa = w["auto_approve"] if w and w["auto_approve"] is not None else int(not ap)
    return {"approvers": ap, "auto_approve": bool(aa)}


def may_approve(user: str, approvers: list[str]) -> bool:
    if not approvers:
        return True
    u = one("SELECT role, groups FROM users WHERE name=?", (user,))
    have = {user} | ({f"role:{u['role']}"} | {f"group:{g}" for g in json.loads(u["groups"] or "[]")} if u else set())
    return bool(have & set(approvers))


def approvals(rid: str) -> list[dict]:
    r = one("SELECT workspace FROM runs WHERE id=?", (rid,))
    ap = ws_policy(r and r["workspace"])["approvers"]
    return [a | {"approvers": ap} for a in rows("SELECT * FROM approvals WHERE run=?", (rid,))]


def approval(rid: str, step: str) -> dict:
    a = one("SELECT * FROM approvals WHERE run=? AND step=?", (rid, step))
    if not a:
        raise KeyError(step)
    return dict(a)


def decide(rid: str, step: str, ok: bool, by: str):
    """Button press by a human; the step shows ``running`` again instead of ``waiting``."""
    approval(rid, step)
    r = one("SELECT workspace FROM runs WHERE id=?", (rid,))
    ap = ws_policy(r and r["workspace"])["approvers"]
    if not may_approve(by, ap):
        raise PermissionError(f"only {', '.join(ap)} may decide approvals in this workspace")
    with transaction() as c:
        cur = c.execute("UPDATE approvals SET status=?, decided=?, by=? WHERE run=? AND step=? AND status='pending'",
                        ("approved" if ok else "rejected", time.time(), by, rid, step))
        if not cur.rowcount:
            raise ValueError("approval is no longer open")
        r = c.execute("SELECT steps FROM runs WHERE id=?", (rid,)).fetchone()
        steps = [s | ({"status": "running"} if s["name"] == step and s.get("status") == "waiting" else {})
                 for s in json.loads(r["steps"] or "[]")]
        c.execute("UPDATE runs SET steps=? WHERE id=?", (json.dumps(steps), rid))


def promotable(rid: str) -> dict:
    """Targets a run may be promoted to (jobs whose promote_from matches its pipeline) and its image artifacts."""
    src = get_run(rid)
    targets = [{"id": j["id"], "name": j["name"], "workspace": j["workspace"] or "default"}
               for j in rows("SELECT id, name, workspace, promote_from FROM jobs WHERE promote_from IS NOT NULL "
                             "AND promote_from NOT IN ('', '[]') ORDER BY name")
               if any(fnmatch.fnmatchcase(src["pipeline"], g) for g in json.loads(j["promote_from"]))]
    images = rows("SELECT id, step, name, digest FROM artifacts WHERE run=? AND kind='image' ORDER BY id", (rid,))
    return {"green": src["status"] == "success", "targets": targets, "images": images,
            "promoted_to": promoted_to(rid)}


def promote(rid: str, job: str, artifact: int | None, by: str) -> str:
    """Start ``job`` with an image a green run built. The server checks the provenance: the source run is green,
    the artifact is one of its images and the target accepts promotions from the source pipeline."""
    src = get_run(rid)
    if src["status"] != "success":
        raise ValueError("only green runs can be promoted")
    j = one("SELECT id, name, ref, workspace, promote_from FROM jobs WHERE id=? OR name=?", (job, job))
    if not j:
        raise KeyError(job)
    if not any(fnmatch.fnmatchcase(src["pipeline"], g) for g in json.loads(j["promote_from"] or "[]")):
        raise ValueError(f"{j['name']} does not accept promotions from {src['pipeline']}")
    img = None
    if artifact is not None:
        img = one("SELECT name, digest FROM artifacts WHERE id=? AND run=? AND kind='image'", (int(artifact), rid))
        if not img:
            raise ValueError("artifact is not an image of this run")
    prov = {"run": rid, "pipeline": src["pipeline"], "number": src["number"], "by": by,
            "sha": src["meta"].get("sha"), **({"image": img["name"], "digest": img["digest"]} if img else {})}
    params = {"image": img["name"], "image_digest": img["digest"] or ""} if img else {}
    meta = {"by": by, "ref": j["ref"], "promoted_from": prov, **({"params": params} if params else {})}
    return new_run(j["id"], j["name"], "promote", meta, j["workspace"] or "default")


def promoted_to(rid: str) -> list[dict]:
    return [{"id": r["id"], "pipeline": r["pipeline"], "number": r["number"], "status": r["status"]}
            for r in rows("SELECT id, pipeline, number, status FROM runs "
                          "WHERE json_extract(meta,'$.promoted_from.run')=? ORDER BY created DESC LIMIT 50", (rid,))]


def children(rid: str, limit=50) -> list[dict]:
    return [run_row(k) for k in db().execute(
        "SELECT * FROM runs WHERE json_extract(meta,'$.parent')=? ORDER BY created DESC LIMIT ?", (rid, limit))]


# ---------- event ingestion ----------
class _Batch:
    """Collects the rows one event report produces, then writes them in one transaction."""

    def __init__(self, run: dict):
        self.run = run
        self.steps = {s["name"]: s for s in run["steps"]}
        self.status, self.started, self.finished = run["status"], run["started"], run["finished"]
        self.route = None
        self.events, self.artifacts, self.deployments, self.clusters, self.approvals = [], [], [], [], []
        self.tests = []

    def add(self, ev: dict):
        kind = str(ev.get("kind", ""))[:32]
        t = float(ev.get("t", time.time()))
        step = ev.get("step")
        handler = getattr(self, "on_" + kind, None)
        if handler:
            handler(ev, t, step)
        self.events.append((self.run["id"], t, kind, str(step)[:64] if step else None,
                            json.dumps(ev, ensure_ascii=False)[:20000]))

    def on_run_start(self, ev, t, step):
        self.status, self.started = "running", self.started or t

    def on_step_start(self, ev, t, step):
        if step in self.steps:
            self.steps[step].update(status="running", started=t, image=ev.get("image"))

    def on_step_end(self, ev, t, step):
        if step in self.steps:
            self.steps[step].update(status=ev.get("status"), duration=ev.get("duration"), reason=ev.get("reason"))

    def on_run_end(self, ev, t, step):
        self.status, self.finished = ev.get("status", "failed"), t
        for s in self.steps.values():
            if s.get("status") in (None, "pending", "running"):
                s["status"] = self.status if s.get("status") == "running" else "skipped"

    def on_artifact(self, ev, t, step):
        r = self.run
        self.artifacts.append((r["id"], r["pipeline"], r["number"], str(step)[:64], str(ev.get("type", "image"))[:16],
                               str(ev.get("name", ""))[:300], str(ev.get("digest") or "")[:100], t))

    def on_tests(self, ev, t, step):
        """Test report of ctx.test_report: counts and the cases (failed first) in their own table, the event stays small."""
        r, n = self.run, lambda k: max(0, int(ev.get(k) or 0))
        s = lambda c, k, cap: str(c.get(k) or "")[:cap]
        cases = [{"name": s(c, "name", 300), "classname": s(c, "classname", 300), "status": s(c, "status", 16),
                  "time": float(c.get("time") or 0), "message": s(c, "message", 500), "output": s(c, "output", 2000)}
                 for c in (ev.pop("cases", None) or [])[:2000] if isinstance(c, dict)]
        self.tests.append((r["id"], r["pipeline"], r["number"], str(step)[:64], str(ev.get("label") or "")[:64],
                           n("total"), n("passed"), n("failed"), n("errors"), n("skipped"),
                           float(ev.get("time") or 0), json.dumps(cases, ensure_ascii=False)[:1_000_000], t))

    def on_deploy(self, ev, t, step):
        r, cluster = self.run, str(ev.get("cluster") or "default")[:64]
        self.deployments.append((r["id"], r["pipeline"], r["number"], str(step)[:64], cluster,
                                 str(ev.get("namespace") or "default")[:64], str(ev.get("job", ""))[:200],
                                 str(ev.get("image") or "")[:300], t))
        # "" token secret = cluster without ACLs
        self.clusters.append((cluster, str(ev.get("addr_secret") or "NOMAD_ADDR")[:64],
                              str(ev.get("token_secret", "NOMAD_TOKEN") or "")[:64], r["workspace"] or "default"))

    def on_approval(self, ev, t, step):
        if step not in self.steps:
            return
        msg, auto = str(ev.get("message") or "")[:500], ev.get("auto")
        if auto and ws_policy(self.run["workspace"])["auto_approve"]:
            self.approvals.append((self.run["id"], str(step)[:64], "approved", msg, t, t, f"auto: {str(auto)[:100]}"))
            return
        if auto:
            msg = (msg + " (auto-approval refused: workspace policy)")[:500]
        self.approvals.append((self.run["id"], str(step)[:64], "pending", msg, t, None, None))
        self.steps[step]["status"] = "waiting"

    def on_route(self, ev, t, step):
        self.route = str(ev.get("path") or "")[:20]   # path chosen by the decision matrix (kit.route)

    def save(self):
        rid = self.run["id"]
        with transaction() as c:
            c.executemany("INSERT INTO events (run,t,kind,step,data) VALUES (?,?,?,?,?)", self.events)
            c.executemany("INSERT INTO artifacts (run,pipeline,number,step,kind,name,digest,t) VALUES (?,?,?,?,?,?,?,?)",
                          self.artifacts)
            c.executemany("INSERT INTO tests (run,pipeline,number,step,label,total,passed,failed,errors,skipped,time,"
                          "cases,t) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", self.tests)
            c.executemany("INSERT INTO deployments (run,pipeline,number,step,cluster,namespace,job,image,t) "
                          "VALUES (?,?,?,?,?,?,?,?,?)", self.deployments)
            # clusters appear with their first deploy; secret names follow the latest deploy
            c.executemany("INSERT INTO clusters (name,addr_secret,token_secret,workspace) VALUES (?,?,?,?) "
                          "ON CONFLICT(name) DO UPDATE SET addr_secret=excluded.addr_secret, "
                          "token_secret=excluded.token_secret", self.clusters)
            c.executemany("INSERT OR IGNORE INTO approvals (run,step,status,message,asked,decided,by) VALUES (?,?,?,?,?,?,?)",
                          self.approvals)
            if self.status in DONE:   # open approvals expire with the run
                c.execute("UPDATE approvals SET status='expired' WHERE run=? AND status='pending'", (rid,))
            if self.route:
                c.execute("UPDATE runs SET meta=json_set(COALESCE(meta,'{}'),'$.route',?) WHERE id=?", (self.route, rid))
            c.execute("UPDATE runs SET status=?, started=?, finished=?, steps=? WHERE id=?",
                      (self.status, self.started, self.finished, json.dumps(list(self.steps.values())), rid))


def apply_events(rid: str, events: list[dict]):
    """Stores events and updates run and step status. Every post is also the agent's sign of life."""
    write("UPDATE runs SET seen=? WHERE id=?", (time.time(), rid))
    run = get_run(rid)
    batch = _Batch(run)
    for ev in events[:MAX_EVENTS]:
        batch.add(ev)
    batch.save()
    if batch.status != run["status"]:
        status_changed(get_run(rid), run["status"])


def status_changed(run: dict, old: str):
    """Commit status on GitHub and notifications; never lets a failure reach the agent's POST."""
    try:
        from . import notify, scm
        j = one("SELECT repo FROM jobs WHERE id=?", (run["job"],))
        scm.report_status(run, j["repo"] if j else None)
        notify.run_changed(run, old)
    except Exception as e:
        print(f"status hooks of {run['id']}: {e}", file=sys.stderr, flush=True)


# ---------- agents: live channel and lost agents ----------
def agent_frames(agent: str) -> Iterator[str]:
    """SSE for an agent: 'job' when the set of queued runs changes (claim now instead of waiting for the next poll),
    'cancel' with run ids of this agent that someone aborted. Not a sign of life: behind proxies a dead agent's
    stream can look open for a long time, so only the agent's POSTs count."""
    gen, queued, cancelled = -1, None, set()
    yield "event: hello\ndata: {}\n\n"
    sent = time.time()
    while True:
        _, gen = wait_for_change(gen, KEEPALIVE)
        out = []
        q = [r["id"] for r in rows("SELECT id FROM runs WHERE status='queued' ORDER BY created")]
        if q and q != queued:
            out.append(f"event: job\ndata: {json.dumps(q)}\n\n")
        queued = q
        ids = [r["id"] for r in rows("SELECT id FROM runs WHERE agent=? AND cancel_req IS NOT NULL "
                                     "AND status IN ('starting','running')", (agent,))]
        new = [i for i in ids if i not in cancelled]
        if new:
            cancelled.update(new)
            out.append(f"event: cancel\ndata: {json.dumps(new)}\n\n")
        # by time, not by "nothing changed": other writes (reports, cluster status) wake this loop every few
        # seconds, and without a frame the agent's read timeout drops the stream
        if not out and time.time() - sent >= KEEPALIVE:
            out.append(": keepalive\n\n")
        if out:
            sent = time.time()
            yield "".join(out)


def requeue(r: dict, timeout: float) -> bool:
    """Puts a lost run back into the queue if that is safe: nothing deployed, no approval asked, attempts left."""
    if (r["attempt"] or 1) >= REQUEUE_MAX or one("SELECT 1 FROM deployments WHERE run=? UNION ALL "
                                                 "SELECT 1 FROM approvals WHERE run=? LIMIT 1", (r["id"], r["id"])):
        return False
    t = time.time()
    with transaction() as c:
        n = (r["attempt"] or 1) + 1
        if not c.execute("UPDATE runs SET status='queued', agent=NULL, seen=NULL, started=NULL, steps='[]', "
                         "cancel_req=NULL, attempt=? WHERE id=? AND status IN ('starting','running') AND attempt IS ?",
                         (n, r["id"], r["attempt"])).rowcount:
            return False
        c.execute("INSERT INTO events (run,t,kind,step,data) VALUES (?,?,?,?,?)", (r["id"], t, "log", "conduit", json.dumps(
            {"t": t, "kind": "log", "step": "conduit", "text": f"↻ agent {r['agent'] or '?'} lost (no sign of life for "
             f"{timeout:g} s): queued again, attempt {n} of {REQUEUE_MAX}"})))
    return True


def reap_lost(timeout: float) -> list[str]:
    """Runs whose agent has not been heard of for ``timeout`` s go back into the queue (see requeue) or fail."""
    lost = rows("SELECT id, agent, attempt FROM runs WHERE status IN ('starting','running') "
                "AND COALESCE(seen, started, created) < ?", (time.time() - timeout,))
    for r in lost:
        if requeue(r, timeout):
            continue
        write("UPDATE runs SET cancel_req=COALESCE(cancel_req, 'server') WHERE id=?", (r["id"],))   # stop it if it returns
        log = [f"✗ agent {r['agent'] or '?'} lost: no sign of life for {timeout:g} s"]
        # deploys the server acknowledged: nobody knows whether they finished, an agent with --nomad checks
        for d in rows("SELECT id, cluster, job, image FROM deployments WHERE run=?", (r["id"],)):
            write("UPDATE deployments SET verify='pending' WHERE id=?", (d["id"],))
            log.append(f"… deploy of {d['job']} ({d['image'] or 'image unknown'}) on {d['cluster']} was acknowledged: "
                       "waiting for an agent with --nomad to verify it")
        apply_events(r["id"], [{"t": time.time(), "kind": "log", "step": "conduit", "text": t} for t in log] +
                     [{"t": time.time(), "kind": "run_end", "status": "failed", "duration": 0}])
    return [r["id"] for r in lost]


def _verdict(d: dict, jobs: dict, timeout: float) -> tuple[str, str] | None:
    """Checks one acknowledged deploy of a lost agent against a cluster report: (verify, note) or None (keep waiting)."""
    j = jobs.get((d["namespace"] or "default", d["job"]))
    dep = (j or {}).get("deployment") or {}
    if d["image"] and j and d["image"] in (j.get("images") or []):
        st = dep.get("status")
        if st == "successful" or (not dep and (j.get("allocs") or {}).get("running")):
            return "verified", f"Nomad runs {d['image']}" + (f", {dep.get('healthy')}/{dep.get('desired')} healthy" if dep else "")
        if st in ("failed", "cancelled"):
            return "failed", f"Nomad deployment {st}: {dep.get('description') or ''}".strip()
    if time.time() - d["t"] > timeout:
        why = ("no image recorded, cannot compare" if not d["image"] else
               "job not found" if not j else f"Nomad does not run {d['image']} (yet)")
        return "unverified", f"not verified within {timeout:g} s: {why}"
    return None


def verify_deploys(cluster: str, status: dict, reporter: str, timeout: float):
    """Called with every cluster report of an agent with --nomad: settles deploys of runs whose agent was lost."""
    pending = rows("SELECT * FROM deployments WHERE cluster=? AND verify='pending'", (cluster,))
    if not pending or not status.get("ok"):
        return
    jobs = {(j.get("namespace") or "default", j.get("id")): j for j in status.get("jobs") or []}
    for d in pending:
        v = _verdict(d, jobs, timeout)
        if not v:
            continue
        write("UPDATE deployments SET verify=?, verify_note=? WHERE id=?", (v[0], v[1][:300], d["id"]))
        mark = {"verified": "✓", "failed": "✗"}.get(v[0], "?")
        apply_events(d["run"], [{"t": time.time(), "kind": "log", "step": "conduit",
                                 "text": f"{mark} agent lost, deploy of {d['job']} {v[0]} by {reporter}: {v[1]}"}])


def start_reaper(timeout: float):
    def loop():
        while True:
            time.sleep(min(30, timeout / 2))
            try:
                for rid in reap_lost(timeout):
                    print(f"run {rid}: agent lost, marked failed", flush=True)
            except Exception as e:   # never lose the thread
                print(f"reaper: {e}", file=sys.stderr, flush=True)
    threading.Thread(target=loop, name="reaper", daemon=True).start()


# ---------- live stream ----------
def stream_frames(rid: str, after: int) -> Iterator[str]:
    """Server-Sent Events for the run view: 'run' (run, approvals, child runs) on change, 'events' (new events,
    id = last seq), 'end' when everything is done. Keepalive every 15 s. Writes wake the stream immediately."""
    get_run(rid)
    last_state, gen, sent = None, -1, time.time()
    while True:
        _, gen = wait_for_change(gen, KEEPALIVE)
        out = []
        run, kids = get_run(rid), children(rid)
        evs = events_after(rid, after)
        full_page = len(evs) == EVENT_PAGE
        if evs:
            after = evs[-1]["seq"]
            out.append(f"id: {after}\nevent: events\ndata: {json.dumps(evs, ensure_ascii=False)}\n\n")
            if full_page:
                gen = -1   # send the rest right away
        state = json.dumps({"run": run, "approvals": approvals(rid), "kids": kids, "promoted_to": promoted_to(rid), "artifacts": artifacts.listing(rid),
                            "tests": tests(rid)},
                           ensure_ascii=False)
        if state != last_state:
            out.append(f"event: run\ndata: {state}\n\n")
            last_state = state
        done = run["status"] in DONE and all(k["status"] in DONE for k in kids) and not full_page
        if done:
            out.append("event: end\ndata: {}\n\n")
        if not out and time.time() - sent >= KEEPALIVE:   # by time: unrelated writes wake this loop too
            out.append(": keepalive\n\n")
        if out:
            sent = time.time()
            yield "".join(out)
        if done:
            return
