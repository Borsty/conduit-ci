"""Cleanup policy for runs: keep the newest N per pipeline and/or runs younger than D days, optionally archive each
run (run row, events, artifacts, deployments, approvals as gzipped JSON) to a directory or S3 before deleting it.

Never deleted: unfinished runs, the newest successful run of each pipeline, runs holding the current deployment of a
Nomad job (Deployments page) or a deploy still waiting for verification. If archiving fails, nothing is deleted.
"""
from __future__ import annotations

import gzip
import json
import os
import sys
import threading
import time
import urllib.parse
from pathlib import Path

from . import artifacts, s3
from .store import one, rows, transaction

KEEP_RUNS = int(os.environ.get("CONDUIT_KEEP_RUNS", 0) or 0)     # per pipeline, 0 = no limit
KEEP_DAYS = float(os.environ.get("CONDUIT_KEEP_DAYS", 0) or 0)   # 0 = no limit
ARCHIVE = os.environ.get("CONDUIT_ARCHIVE", "").strip()           # "" | file:///dir | s3://bucket/prefix
INTERVAL = 3600
TABLES = ("events", "artifacts", "deployments", "approvals", "tests")


def enabled() -> bool:
    return bool(KEEP_RUNS or KEEP_DAYS)


def candidates(keep_runs=None, keep_days=None, now=None) -> list[dict]:
    """Runs the policy would delete, oldest first."""
    keep_runs = KEEP_RUNS if keep_runs is None else keep_runs
    keep_days = KEEP_DAYS if keep_days is None else keep_days
    if not (keep_runs or keep_days):
        return []
    now = now or time.time()
    protected = {r["id"] for r in rows(
        "SELECT id FROM runs r WHERE status='success' AND number=(SELECT MAX(number) FROM runs x "
        "WHERE x.pipeline=r.pipeline AND x.status='success')")}
    protected |= {r["run"] for r in rows(
        "SELECT run FROM deployments d WHERE verify='pending' OR id=(SELECT MAX(id) FROM deployments x "
        "WHERE x.cluster=d.cluster AND COALESCE(x.namespace,'default')=COALESCE(d.namespace,'default') AND x.job=d.job)")}
    out = []
    for pl in [r["pipeline"] for r in rows("SELECT DISTINCT pipeline FROM runs")]:
        done = rows("SELECT id, pipeline, number, status, created, finished FROM runs "
                    "WHERE pipeline=? AND status IN ('success','failed','cancelled') ORDER BY number DESC", (pl,))
        for i, r in enumerate(done):
            old = keep_days and (r["finished"] or r["created"] or now) < now - keep_days * 86400
            if (keep_runs and i >= keep_runs or old) and r["id"] not in protected:
                out.append(r)
    return sorted(out, key=lambda r: r["created"] or 0)


def export(rid: str) -> bytes:
    run = dict(one("SELECT * FROM runs WHERE id=?", (rid,)))
    doc = {"format": "conduit-run/1", "run": run}
    for t in TABLES:
        doc[t] = rows(f"SELECT * FROM {t} WHERE run=? ORDER BY rowid", (rid,))
    return gzip.compress(json.dumps(doc, ensure_ascii=False).encode(), 6)


def _key(r: dict) -> str:
    return f"{r['pipeline']}/{r['number']:06d}-{r['id']}.json.gz"


# ---------- targets ----------
def _put_file(base: str, key: str, data: bytes):
    path = Path(base) / key
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _put_s3(bucket: str, key: str, data: bytes):
    s3.request("PUT", bucket, key, data, "application/gzip", 60)


def archive(r: dict, target: str | None = None):
    target = ARCHIVE if target is None else target
    if not target:
        return
    u = urllib.parse.urlsplit(target)
    key = _key(r)
    if u.scheme == "file":
        _put_file(u.path, key, export(r["id"]))
    elif u.scheme == "s3":
        bucket, prefix = s3.split(target)
        _put_s3(bucket, f"{prefix}/{key}".lstrip("/"), export(r["id"]))
    else:
        raise ValueError(f"archive target must be file:///dir or s3://bucket/prefix, not {target!r}")


def delete(rid: str):
    shas = [r["sha"] for r in rows("SELECT sha FROM artifacts WHERE run=? AND sha IS NOT NULL", (rid,))]
    with transaction() as c:
        for t in TABLES:
            c.execute(f"DELETE FROM {t} WHERE run=?", (rid,))
        c.execute("DELETE FROM runs WHERE id=?", (rid,))
    artifacts.release(shas)   # files no other run (re-run) still references


def cleanup(dry_run=False, log=print) -> dict:
    """Applies the policy once. Stops at the first archive error (target down: retry next hour)."""
    todo = candidates()
    done = 0
    for r in todo:
        if dry_run:
            log(f"would remove {r['pipeline']} #{r['number']} ({r['status']})")
            continue
        try:
            archive(r)
        except Exception as e:
            log(f"retention: archiving {r['pipeline']} #{r['number']} failed, nothing deleted: {e}")
            break
        delete(r["id"])
        done += 1
    if done:
        log(f"retention: removed {done} run(s)" + (f", archived to {ARCHIVE}" if ARCHIVE else ""))
    return {"candidates": len(todo), "removed": done}


def start():
    if not enabled():
        return

    def loop():
        while True:
            try:
                cleanup(log=lambda m: print(m, flush=True))
            except Exception as e:   # never lose the thread
                print(f"retention: {e}", file=sys.stderr, flush=True)
            time.sleep(INTERVAL)
    threading.Thread(target=loop, name="retention", daemon=True).start()
