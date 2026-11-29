"""Git hosting: push webhooks (GitHub format) behind strict gates, and commit statuses back to GitHub.

Gates of a webhook delivery, in this order; the first one that says no ends it (and the reply says which):
  1. the job has a webhook secret (else 404)        2. HMAC-SHA256 signature over the raw body (else 401)
  3. delivery ID not seen before (replays)          4. event is ``push`` (``ping`` is answered, others ignored)
  5. repository in the payload is the job's repo    6. pushed branch is the job's branch, not a deletion
  7. no skip marker in the head commit message      8. sender not in ``CONDUIT_HOOK_IGNORE_SENDERS`` (bots)
  9. no run of this job for that commit yet         10. no run of this job still queued (it builds the newest head)
 11. at most ``CONDUIT_HOOK_MAX_RUNS`` webhook runs per job and hour (429)
A pipeline that pushes to its own branch therefore needs ``[skip ci]`` in its commit message, or a bot sender in
the ignore list; gate 11 stops it anyway. Commit statuses never cause pushes, so they cannot loop.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.request

from . import vault
from .store import one, write
from .inputs import branch_ok

SKIP = re.compile(r"\[(skip ci|ci skip|no ci|skip conduit|conduit skip)\]", re.I)
MAX_RUNS = int(os.environ.get("CONDUIT_HOOK_MAX_RUNS", 6))
IGNORE_SENDERS = {s.strip().lower() for s in os.environ.get("CONDUIT_HOOK_IGNORE_SENDERS", "").split(",") if s.strip()}
STATUS_SECRET = os.environ.get("CONDUIT_GITHUB_STATUS_SECRET", "GITHUB_STATUS_TOKEN")   # name of a Conduit secret
PUBLIC_URL = os.environ.get("CONDUIT_PUBLIC_URL", "").rstrip("/")
GITHUB_API = os.environ.get("CONDUIT_GITHUB_API", "https://api.github.com").rstrip("/")


class Refused(Exception):
    def __init__(self, code: int, why: str):
        super().__init__(why)
        self.code, self.why = code, why


# ---------- webhook secret per job ----------
def new_hook_secret(jid: str) -> str:
    s = secrets.token_urlsafe(32)
    write("UPDATE jobs SET hook=? WHERE id=?", (vault.encrypt(f"hook:{jid}", s), jid))
    return s


def drop_hook(jid: str):
    write("UPDATE jobs SET hook=NULL WHERE id=?", (jid,))


def repo_key(url: str) -> str:
    """host/owner/repo of an http(s) or ssh Git URL, lower case, without .git."""
    u = re.sub(r"^(https?://|ssh://)?(git@)?", "", (url or "").strip().lower()).replace(":", "/", 1)
    return re.sub(r"(\.git)?/?$", "", u)


def _seen_delivery(did: str) -> bool:
    write("DELETE FROM hook_deliveries WHERE t < ?", (time.time() - 7 * 86400,))
    return not write("INSERT OR IGNORE INTO hook_deliveries (id, t) VALUES (?, ?)", (did[:100], time.time())).rowcount


def github_push(job: dict, headers, raw: bytes) -> dict:
    """Runs the gates; returns the payload facts for a run or raises Refused."""
    if not job or not job["hook"]:
        raise Refused(404, "no webhook for this job")
    secret = vault.decrypt(f"hook:{job['id']}", job["hook"])
    want = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, headers.get("X-Hub-Signature-256", "")):
        raise Refused(401, "bad signature")
    did = headers.get("X-GitHub-Delivery", "")
    if not did or _seen_delivery(did):
        raise Refused(200, "duplicate delivery")
    event = headers.get("X-GitHub-Event", "")
    if event == "ping":
        raise Refused(200, "pong")
    if event != "push":
        raise Refused(202, f"event {event!r} ignored")
    p = json.loads(raw)
    repo = p.get("repository") or {}
    if repo_key(job["repo"]) not in {repo_key(repo.get(k, "")) for k in ("clone_url", "html_url", "ssh_url")}:
        raise Refused(403, "repository does not match the job")
    ref = str(p.get("ref") or "")
    branch = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ""
    if not branch_ok(job, branch):
        raise Refused(202, f"{ref} is not built by this job")
    sha = str(p.get("after") or "")
    if p.get("deleted") or not re.fullmatch(r"[0-9a-f]{40}", sha) or set(sha) == {"0"}:
        raise Refused(202, "branch deleted")
    msg = (p.get("head_commit") or {}).get("message") or ""
    if SKIP.search(msg):
        raise Refused(202, "skip marker in commit message")
    sender = str((p.get("sender") or {}).get("login") or "")
    if sender.lower() in IGNORE_SENDERS:
        raise Refused(202, f"sender {sender} is ignored")
    if one("SELECT 1 FROM runs WHERE job=? AND json_extract(meta,'$.sha')=?", (job["id"], sha)):
        raise Refused(202, "commit already built")
    remember_sha(job, branch, sha)   # the poller must not queue it again
    if one("SELECT 1 FROM runs WHERE job=? AND status IN ('queued','starting') AND json_extract(meta,'$.ref') IS ?",
           (job["id"], branch)):
        raise Refused(202, "a run is still queued, it builds the newest commit")
    n = one("SELECT COUNT(*) AS n FROM runs WHERE job=? AND source='webhook' AND created > ?",
            (job["id"], time.time() - 3600))["n"]
    if n >= MAX_RUNS:
        raise Refused(429, f"{n} webhook runs in the last hour (limit {MAX_RUNS})")
    return {"by": f"github:{sender}"[:64], "ref": branch, "commit": sha[:12], "sha": sha,
            "message": msg.splitlines()[0][:200] if msg else ""}



def remember_sha(job, branch: str, sha: str):
    """Last seen commit of a branch: ``jobs.polled_sha`` for single-branch jobs, ``job_branches`` for multibranch."""
    if job["branches"]:
        write("INSERT INTO job_branches VALUES (?,?,?) ON CONFLICT(job, branch) DO UPDATE SET sha=excluded.sha",
              (job["id"], branch, sha))
    else:
        write("UPDATE jobs SET polled_sha=? WHERE id=?", (sha, job["id"]))


# ---------- commit status ----------
def _github_repo(url: str) -> str | None:
    k = repo_key(url)
    return k[len("github.com/"):] if k.startswith("github.com/") and k.count("/") == 2 else None


STATE = {"queued": "pending", "starting": "pending", "running": "pending", "success": "success",
         "failed": "failure", "cancelled": "error"}


def report_status(run: dict, repo: str | None):
    """Sets the GitHub commit status of a run (background thread; no token or no GitHub repo: nothing)."""
    meta = run.get("meta") or {}
    gh, sha = _github_repo(repo or ""), meta.get("sha")
    if not gh or not sha or not re.fullmatch(r"[0-9a-f]{40}", sha):
        return
    try:
        token = vault.secret_value(STATUS_SECRET, run.get("workspace"))
    except KeyError:
        return
    body = {"state": STATE.get(run["status"], "pending"), "context": f"conduit/{run['pipeline']}"[:100],
            "description": f"#{run['number']} {run['status']}"}
    if PUBLIC_URL:
        body["target_url"] = f"{PUBLIC_URL}{os.environ.get('CONDUIT_BASE', '').rstrip('/')}/#/runs/{run['id']}"

    def send():
        req = urllib.request.Request(f"{GITHUB_API}/repos/{gh}/statuses/{sha}", data=json.dumps(body).encode(),
                                     method="POST", headers={"Authorization": f"Bearer {token}",
                                                             "Accept": "application/vnd.github+json",
                                                             "User-Agent": "conduit-ci"})
        try:
            urllib.request.urlopen(req, timeout=15).close()
        except Exception as e:
            print(f"github status {gh}@{sha[:12]}: {e}", file=sys.stderr, flush=True)
    threading.Thread(target=send, name="github-status", daemon=True).start()
