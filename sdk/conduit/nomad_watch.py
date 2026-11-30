"""Live state of the Nomad clusters for the "Deployments" page.

The conduit server sits in an internal network without internet access and cannot query Nomad itself. An agent with
``--nomad`` therefore fetches the cluster list every ``interval`` seconds (``/api/clusters``: name, secret names, jobs
deployed by CI), reads address and token from the secrets and reports the result to ``/api/clusters/<name>/status``.

Nomad HTTP API (read-only): ``/v1/jobs`` (all jobs with summary), and for jobs deployed by CI also
``/v1/job/<id>`` (version, images) and ``/v1/job/<id>/deployment`` (rollout state). As of 2026-11-28 only tested
against a demo Nomad.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

MAX_JOBS = 300


def _get(addr, token, path, ns=None):
    q = {"namespace": ns} if ns else {}
    url = addr.rstrip("/") + path + ("?" + urllib.parse.urlencode(q) if q else "")
    req = urllib.request.Request(url, headers={"X-Nomad-Token": token, "User-Agent": "conduit-agent"} if token else {})
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read()
        return json.loads(raw) if raw and raw != b"null" else None


def _summary(js: dict) -> dict:
    """Allocations summed over all task groups."""
    tot: dict[str, int] = {}
    for g in ((js or {}).get("Summary") or {}).values():
        for k in ("Running", "Starting", "Queued", "Failed", "Lost", "Complete"):
            tot[k.lower()] = tot.get(k.lower(), 0) + int(g.get(k) or 0)
    return tot


def cluster_status(addr: str, token: str, tracked: list[dict]) -> dict:
    jobs = []
    # Instances of parameterized/periodic jobs (e.g. every on-demand agent) are folded into their parent: Nomad keeps
    # each one, dead, until its garbage collection, and they would crowd out the real jobs
    for j in [j for j in _get(addr, token, "/v1/jobs", "*") or [] if not j.get("ParentID")][:MAX_JOBS]:
        kids = ((j.get("JobSummary") or {}).get("Children") or {})
        jobs.append({"id": j.get("ID"), "namespace": j.get("Namespace") or "default", "type": j.get("Type"),
                     "status": j.get("Status"), "allocs": _summary(j.get("JobSummary")), "stop": bool(j.get("Stop")),
                     **({"children": {k.lower(): int(v or 0) for k, v in kids.items()}} if any(kids.values()) else {})})
    by_key = {(j["namespace"], j["id"]): j for j in jobs}
    for t in tracked:
        key = (t.get("namespace") or "default", t["job"])
        j = by_key.get(key)
        if j is None:   # e.g. namespace list without permission on "*": ask one by one
            j = {"id": t["job"], "namespace": key[0], "status": "missing", "allocs": {}}
            jobs.append(j)
            by_key[key] = j
        j["tracked"] = True
        try:
            full = _get(addr, token, f"/v1/job/{urllib.parse.quote(t['job'], safe='')}", key[0])
        except urllib.error.HTTPError as e:
            if e.code != 404:
                j["error"] = f"HTTP {e.code}"
            continue
        if not full:
            continue
        j.update(status=full.get("Status", j["status"]), version=full.get("Version"), stable=full.get("Stable"),
                 images=sorted({(tk.get("Config") or {}).get("image") for g in full.get("TaskGroups") or []
                                for tk in g.get("Tasks") or [] if (tk.get("Config") or {}).get("image")}))
        dep = _get(addr, token, f"/v1/job/{urllib.parse.quote(t['job'], safe='')}/deployment", key[0])
        if dep:
            groups = dep.get("TaskGroups") or {}
            j["deployment"] = {
                "status": dep.get("Status"), "description": dep.get("StatusDescription"), "version": dep.get("JobVersion"),
                "desired": sum(int(g.get("DesiredTotal") or 0) for g in groups.values()),
                "healthy": sum(int(g.get("HealthyAllocs") or 0) for g in groups.values()),
                "unhealthy": sum(int(g.get("UnhealthyAllocs") or 0) for g in groups.values()),
                "placed": sum(int(g.get("PlacedAllocs") or 0) for g in groups.values())}
    jobs.sort(key=lambda j: (not j.get("tracked"), j["namespace"], j["id"] or ""))
    return {"ok": True, "jobs": jobs}


def report_once(client):
    for c in client.get("/api/clusters") or []:
        try:
            ws = f"?ws={c.get('workspace') or 'default'}"   # workspace secret before the global one
            addr = client.get(f"/api/secrets/{c['addr_secret']}{ws}")["value"]
            token = client.get(f"/api/secrets/{c['token_secret']}{ws}")["value"] if c.get("token_secret") else ""
            st = cluster_status(addr, token, c.get("jobs") or [])
        except Exception as e:   # the error belongs in the UI, not just in the agent log
            msg = str(e)
            st = {"ok": False, "error": msg[:300]}
        client.post(f"/api/clusters/{c['name']}/status", st)


def start(client, interval: float = 10):
    def loop():
        while True:
            try:
                report_once(client)
            except Exception as e:
                print(f"[conduit] Nomad query: {e}")
            time.sleep(interval)
    threading.Thread(target=loop, name="nomad-watch", daemon=True).start()
