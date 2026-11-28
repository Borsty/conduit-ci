"""Live-Zustand der Nomad-Cluster für die Seite „Deployments“.

Der cicd-Server hängt in einem internen Netz ohne Internet und kann Nomad nicht selbst fragen. Ein Agent mit
``--nomad`` holt deshalb alle ``interval`` Sekunden die Cluster-Liste (``/api/clusters``: Name, Secret-Namen, per CI
deployte Jobs), liest Adresse und Token aus den Secrets und meldet das Ergebnis an ``/api/clusters/<name>/status``.

Nomad-HTTP-API (nur lesend): ``/v1/jobs`` (alle Jobs mit Zusammenfassung), für die per CI deployten Jobs zusätzlich
``/v1/job/<id>`` (Version, Images) und ``/v1/job/<id>/deployment`` (Rollout-Zustand). Stand 2026-11-28 nur gegen
einen nachgebauten Nomad getestet.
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
    req = urllib.request.Request(url, headers={"X-Nomad-Token": token, "User-Agent": "cicd-agent"} if token else {})
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read()
        return json.loads(raw) if raw and raw != b"null" else None


def _summary(js: dict) -> dict:
    """Allocations über alle Task-Gruppen summiert."""
    tot: dict[str, int] = {}
    for g in ((js or {}).get("Summary") or {}).values():
        for k in ("Running", "Starting", "Queued", "Failed", "Lost", "Complete"):
            tot[k.lower()] = tot.get(k.lower(), 0) + int(g.get(k) or 0)
    return tot


def cluster_status(addr: str, token: str, tracked: list[dict]) -> dict:
    jobs = []
    for j in (_get(addr, token, "/v1/jobs", "*") or [])[:MAX_JOBS]:
        jobs.append({"id": j.get("ID"), "namespace": j.get("Namespace") or "default", "type": j.get("Type"),
                     "status": j.get("Status"), "allocs": _summary(j.get("JobSummary")), "stop": bool(j.get("Stop"))})
    by_key = {(j["namespace"], j["id"]): j for j in jobs}
    for t in tracked:
        key = (t.get("namespace") or "default", t["job"])
        j = by_key.get(key)
        if j is None:   # z. B. Namespace-Liste ohne Recht auf "*": einzeln nachfragen
            j = {"id": t["job"], "namespace": key[0], "status": "fehlt", "allocs": {}}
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
            ws = f"?ws={c.get('workspace') or 'default'}"   # Workspace-Secret vor globalem
            addr = client.get(f"/api/secrets/{c['addr_secret']}{ws}")["value"]
            token = client.get(f"/api/secrets/{c['token_secret']}{ws}")["value"] if c.get("token_secret") else ""
            st = cluster_status(addr, token, c.get("jobs") or [])
        except Exception as e:   # Fehler gehört in die UI, nicht nur ins Agent-Log
            msg = str(e)
            st = {"ok": False, "error": msg[:300]}
        client.post(f"/api/clusters/{c['name']}/status", st)


def start(client, interval: float = 10):
    def loop():
        while True:
            try:
                report_once(client)
            except Exception as e:
                print(f"[cicd] Nomad-Abfrage: {e}")
            time.sleep(interval)
    threading.Thread(target=loop, name="nomad-watch", daemon=True).start()
