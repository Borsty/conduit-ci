"""Polls the Git remotes of jobs with ``poll`` set and queues a run when their branch moves (no webhook needed).

Uses Git's smart-HTTP ref advertisement (``/info/refs?service=git-upload-pack``), so the server needs no git binary.
Only http(s) repositories; the first look at a job only remembers the commit. Multibranch jobs (``branches`` regex)
watch every matching branch; a branch that appears later is built at once.
"""
from __future__ import annotations

import base64
import os
import sys
import threading
import time
import urllib.request

from .inputs import branch_ok
from .runs import new_run
from .store import one, rows, write
from .vault import secret, secret_value

INTERVAL = max(30, int(os.environ.get("CONDUIT_POLL_INTERVAL", 120)))


def remote_heads(repo: str, timeout: float = 15, token: str = "") -> dict[str, str] | None:
    """All branches of the remote, {name: sha}, or None for a non-HTTP repo. ``token``: HTTPS access token,
    or ``user:password``."""
    if not repo.startswith(("https://", "http://")):
        return None
    url = repo.rstrip("/") + ("" if repo.rstrip("/").endswith(".git") else ".git") + "/info/refs?service=git-upload-pack"
    h = {"User-Agent": "conduit-ci", "Git-Protocol": "version=1"}
    if token:
        h["Authorization"] = "Basic " + base64.b64encode((token if ":" in token else f"x-access-token:{token}").encode()).decode()
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read(4_000_000)
    out = {}
    for line in body.split(b"\n"):   # pkt-lines: "<4 hex len><sha> <ref>[\0caps]"
        parts = line.split(b"\0")[0].split(b" ")
        if len(parts) == 2 and parts[1].startswith(b"refs/heads/"):
            out[parts[1][len(b"refs/heads/"):].decode(errors="replace")] = parts[0][-40:].decode()
    return out


def remote_head(repo: str, ref: str, timeout: float = 15, token: str = "") -> str | None:
    """Commit the branch ``ref`` points to, or None (unknown branch, non-HTTP repo)."""
    return (remote_heads(repo, timeout, token) or {}).get(ref)


def git_token(j) -> str:
    """HTTPS token from the job's Git credentials secret ('' without one, or if it holds an SSH key)."""
    if not j["git_secret"]:
        return ""
    v, kind = secret(j["git_secret"], j["workspace"])
    v = v.strip()
    if kind == "key" or v.startswith("-----BEGIN"):
        return ""
    return v   # token, or user:password (type login)


def _queue(j, branch, sha, how):
    busy = one("SELECT 1 FROM runs WHERE job=? AND status IN ('queued','starting') AND json_extract(meta,'$.ref') IS ?",
               (j["id"], branch))
    if busy:
        return
    rid = new_run(j["id"], j["name"], "poll", {"by": "poll", "ref": branch, "commit": sha[:12], "sha": sha},
                  j["workspace"] or "default")
    print(f"poll {j['name']}: {branch} {how} {sha[:12]}, Run {rid}", flush=True)


def poll_once():
    for j in rows("SELECT id, name, repo, ref, branches, workspace, polled_sha, git_secret FROM jobs WHERE poll=1 AND COALESCE(promote_from,'') IN ('','[]')"):
        try:
            heads = remote_heads(j["repo"], token=git_token(j))
        except Exception as e:   # network trouble: try again next round
            print(f"poll {j['name']}: {e}", file=sys.stderr, flush=True)
            continue
        if heads is None:
            continue
        if not j["branches"]:
            sha = heads.get(j["ref"])
            if not sha or sha == j["polled_sha"]:
                continue
            write("UPDATE jobs SET polled_sha=? WHERE id=?", (sha, j["id"]))
            if j["polled_sha"]:
                _queue(j, j["ref"], sha, "->")
            continue
        # multibranch: every matching branch; the first look at the job only remembers, later new branches build
        known = {r["branch"]: r["sha"] for r in rows("SELECT branch, sha FROM job_branches WHERE job=?", (j["id"],))}
        first = not known
        want = {b: s for b, s in heads.items() if branch_ok(j, b)}
        for b, sha in want.items():
            if known.get(b) == sha:
                continue
            write("INSERT INTO job_branches VALUES (?,?,?) ON CONFLICT(job, branch) DO UPDATE SET sha=excluded.sha",
                  (j["id"], b, sha))
            if not first:
                _queue(j, b, sha, "->" if b in known else "new at")
        for b in set(known) - set(want):   # deleted on the remote (or no longer matching)
            write("DELETE FROM job_branches WHERE job=? AND branch=?", (j["id"], b))


def start():
    def loop():
        while True:
            try:
                poll_once()
            except Exception as e:   # never lose the thread
                print(f"poll: {e}", file=sys.stderr, flush=True)
            time.sleep(INTERVAL)
    threading.Thread(target=loop, name="poller", daemon=True).start()
