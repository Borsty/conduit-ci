"""Prometheus scrape endpoint ``GET /api/metrics`` (text exposition format 0.0.4).

Any API token works; give the scraper its own with no secret access: ``python server.py token prometheus -``.
Counts come from the database at scrape time; connection gauges from ``metrics`` (memory, reset on restart).
"""
from __future__ import annotations

import time

from .. import metrics
from ..store import rows
from ..web import Reply, route

STATUSES = ("queued", "running", "success", "failed", "cancelled")


def _esc(v) -> str:
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class _Out:
    def __init__(self):
        self.lines = []

    def metric(self, name, kind, help_, samples):
        self.lines += [f"# HELP {name} {help_}", f"# TYPE {name} {kind}"]
        for labels, value in samples:
            lab = ",".join(f'{k}="{_esc(v)}"' for k, v in labels.items())
            self.lines.append(f"{name}{{{lab}}} {value}" if lab else f"{name} {value}")


def render() -> str:
    o, now = _Out(), time.time()
    by = rows("SELECT pipeline, status, COUNT(*) n FROM runs GROUP BY pipeline, status")
    o.metric("conduit_runs", "gauge", "Runs in the database by pipeline and status",
             [({"pipeline": r["pipeline"], "status": r["status"]}, r["n"]) for r in by])
    o.metric("conduit_queue_length", "gauge", "Runs waiting for an agent",
             [({}, sum(r["n"] for r in by if r["status"] == "queued"))])
    o.metric("conduit_running", "gauge", "Runs in progress",
             [({}, sum(r["n"] for r in by if r["status"] == "running"))])
    old = rows("SELECT MIN(created) t FROM runs WHERE status='queued'")[0]["t"]
    o.metric("conduit_queue_oldest_seconds", "gauge", "Age of the oldest queued run (0 if none)",
             [({}, round(now - old, 1) if old else 0)])
    last = rows("SELECT r.pipeline, r.status, r.number, r.started, r.finished FROM runs r WHERE r.number="
                "(SELECT MAX(number) FROM runs x WHERE x.pipeline=r.pipeline AND x.finished IS NOT NULL)")
    o.metric("conduit_last_run_duration_seconds", "gauge", "Duration of the newest finished run",
             [({"pipeline": r["pipeline"]}, round(r["finished"] - r["started"], 2)) for r in last if r["started"]])
    o.metric("conduit_last_run_success", "gauge", "1 if the newest finished run succeeded",
             [({"pipeline": r["pipeline"]}, int(r["status"] == "success")) for r in last])
    o.metric("conduit_last_run_finished_timestamp_seconds", "gauge", "When the newest finished run ended",
             [({"pipeline": r["pipeline"]}, round(r["finished"], 1)) for r in last])
    tests = rows("SELECT t.pipeline, SUM(t.passed) p, SUM(t.failed) f, SUM(t.errors) e, SUM(t.skipped) s FROM tests t "
                 "WHERE t.number=(SELECT MAX(number) FROM tests x WHERE x.pipeline=t.pipeline) GROUP BY t.pipeline")
    o.metric("conduit_tests", "gauge", "Test cases of the newest run with a test report, by result",
             [({"pipeline": r["pipeline"], "result": k}, r[c] or 0) for r in tests
              for k, c in (("passed", "p"), ("failed", "f"), ("error", "e"), ("skipped", "s"))])
    snap = metrics.snapshot(0)
    cur = snap["current"]
    o.metric("conduit_http_connections", "gauge", "Open HTTP connections", [({}, cur["connections"])])
    o.metric("conduit_http_in_flight", "gauge", "Requests being handled", [({}, cur["in_flight"])])
    o.metric("conduit_streams", "gauge", "Live event streams in use", [({}, cur["streams"])])
    o.metric("conduit_agent_streams", "gauge", "Streams per agent seen in the last 24 h",
             [({"agent": a["agent"]}, a["streams"]) for a in snap["agents"]])
    o.metric("conduit_agent_last_seen_timestamp_seconds", "gauge", "Last contact of each agent",
             [({"agent": a["agent"]}, round(a["seen"], 1)) for a in snap["agents"] if a.get("seen")])
    o.metric("conduit_start_timestamp_seconds", "gauge", "Server start", [({}, round(metrics.started, 1))])
    return "\n".join(o.lines) + "\n"


@route("GET", "/metrics")
def scrape(req):
    return Reply(200, render().encode(), ctype="text/plain; version=0.0.4")
