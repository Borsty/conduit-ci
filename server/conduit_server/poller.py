"""Polls the Git remotes of jobs with ``poll`` set and queues a run when their branch moves (no webhook needed).

Uses Git's smart-HTTP ref advertisement (``/info/refs?service=git-upload-pack``), so the server needs no git binary.
Only http(s) repositories; the first look at a job only remembers the commit.
"""
from __future__ import annotations

import base64
import os
import sys
import threading
import time
import urllib.request

from .runs import new_run
from .store import one, rows, write
from .vault import secret_value

INTERVAL = max(30, int(os.environ.get("CONDUIT_POLL_INTERVAL", 120)))


def remote_head(repo: str, ref: str, timeout: float = 15, token: str = "") -> str | None:
    """Commit the branch ``ref`` points to, or None (unknown branch, non-HTTP repo). ``token``: HTTPS access token."""
    if not repo.startswith(("https://", "http://")):
        return None
    url = repo.rstrip("/") + ("" if repo.rstrip("/").endswith(".git") else ".git") + "/info/refs?service=git-upload-pack"
    h = {"User-Agent": "conduit-ci", "Git-Protocol": "version=1"}
    if token:
        h["Authorization"] = "Basic " + base64.b64encode(f"x-access-token:{token}".encode()).decode()
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read(4_000_000)
    want = f"refs/heads/{ref}".encode()
    for line in body.split(b"\n"):   # pkt-lines: "<4 hex len><sha> <ref>[\0caps]"
        parts = line.split(b"\0")[0].split(b" ")
        if len(parts) == 2 and parts[1] == want:
            return parts[0][-40:].decode()
    return None


def git_token(j) -> str:
    """HTTPS token from the job's Git credentials secret ('' without one, or if it holds an SSH key)."""
    if not j["git_secret"]:
        return ""
    v = secret_value(j["git_secret"], j["workspace"]).strip()
    return "" if v.startswith("-----BEGIN") else v


def poll_once():
    for j in rows("SELECT id, name, repo, ref, workspace, polled_sha, git_secret FROM jobs WHERE poll=1"):
        try:
            sha = remote_head(j["repo"], j["ref"], token=git_token(j))
        except Exception as e:   # network trouble: try again next round
            print(f"poll {j['name']}: {e}", file=sys.stderr, flush=True)
            continue
        if not sha or sha == j["polled_sha"]:
            continue
        write("UPDATE jobs SET polled_sha=? WHERE id=?", (sha, j["id"]))
        busy = one("SELECT 1 FROM runs WHERE job=? AND status IN ('queued','starting')", (j["id"],))
        if j["polled_sha"] and not busy:
            rid = new_run(j["id"], j["name"], "poll", {"by": "poll", "ref": j["ref"], "commit": sha[:12], "sha": sha},
                          j["workspace"] or "default")
            print(f"poll {j['name']}: {j['ref']} -> {sha[:12]}, Run {rid}", flush=True)


def start():
    def loop():
        while True:
            try:
                poll_once()
            except Exception as e:   # never lose the thread
                print(f"poll: {e}", file=sys.stderr, flush=True)
            time.sleep(INTERVAL)
    threading.Thread(target=loop, name="poller", daemon=True).start()
