"""Notifications when a pipeline fails or recovers (failed → success), nothing for every green run.

The target URL is a Conduit secret (``CONDUIT_NOTIFY_SECRET``, default ``NOTIFY_URL``; a workspace secret wins over
the global one), so a Slack webhook or ntfy topic never sits in the config. ``CONDUIT_NOTIFY_FORMAT``:
``json`` (plain POST), ``slack`` (incoming webhook, also Mattermost/Rocket.Chat) or ``ntfy``. Sent from a
background thread; a failing target only logs.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.request

from . import vault
from .store import one

SECRET = os.environ.get("CONDUIT_NOTIFY_SECRET", "NOTIFY_URL")
FORMAT = os.environ.get("CONDUIT_NOTIFY_FORMAT", "json").strip().lower()
PUBLIC_URL = os.environ.get("CONDUIT_PUBLIC_URL", "").rstrip("/")


def event_of(run: dict, old: str) -> str | None:
    """'failed', 'recovered' or None. Compares with the pipeline's previous finished run."""
    if run["status"] not in ("failed", "success") or old in ("failed", "success", "cancelled"):
        return None
    if run["status"] == "failed":
        return "failed"
    prev = one("SELECT status FROM runs WHERE pipeline=? AND number<? AND status IN ('success','failed') "
               "ORDER BY number DESC LIMIT 1", (run["pipeline"], run["number"]))
    return "recovered" if prev and prev["status"] == "failed" else None


def message(run: dict, event: str) -> tuple[str, str, str]:
    meta = run.get("meta") or {}
    title = f"{run['pipeline']} #{run['number']} " + ("failed" if event == "failed" else "is green again")
    failed = [s["name"] for s in run.get("steps") or [] if s.get("status") == "failed"]
    text = " · ".join(x for x in (f"commit {meta['commit']}" if meta.get("commit") else "",
                                   f"by {meta['by']}" if meta.get("by") else "",
                                   f"step {', '.join(failed)}" if failed else "") if x)
    link = f"{PUBLIC_URL}{os.environ.get('CONDUIT_BASE', '').rstrip('/')}/#/runs/{run['id']}" if PUBLIC_URL else ""
    return title, text, link


def request(url: str, run: dict, event: str) -> urllib.request.Request:
    title, text, link = message(run, event)
    if FORMAT == "slack":
        body = {"text": f"{'❌' if event == 'failed' else '✅'} *{title}*" + (f"\n{text}" if text else "") +
                (f"\n<{link}|open run>" if link else "")}
        return urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    if FORMAT == "ntfy":
        h = {"Title": title, "Tags": "x" if event == "failed" else "white_check_mark",
             "Priority": "high" if event == "failed" else "default"}
        if link:
            h["Click"] = link
        return urllib.request.Request(url, (text or title).encode(), h)
    body = {"event": event, "title": title, "text": text, "url": link, "run": run["id"], "pipeline": run["pipeline"],
            "number": run["number"], "status": run["status"], "commit": (run.get("meta") or {}).get("commit")}
    return urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})


def run_changed(run: dict, old: str):
    event = event_of(run, old)
    if not event:
        return
    try:
        url = vault.secret_value(SECRET, run.get("workspace"))
    except KeyError:
        return   # notifications not set up
    if not url.startswith(("https://", "http://")):
        print(f"notify: secret {SECRET} is not a URL", file=sys.stderr, flush=True)
        return
    req = request(url, run, event)
    req.add_header("User-Agent", "conduit-ci")

    def send():
        try:
            urllib.request.urlopen(req, timeout=15).close()
        except Exception as e:
            print(f"notify {run['pipeline']} #{run['number']} ({event}): {e}", file=sys.stderr, flush=True)
    threading.Thread(target=send, name="notify", daemon=True).start()
