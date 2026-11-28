"""CLI: python -m cicd run|steps|login|agent|provision"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from .client import Client, save_config
from .runner import Run, git_meta, load_pipeline, workspace_of


def main(argv=None):
    ap = argparse.ArgumentParser(prog="cicd", description="Python-Pipelines lokal oder über den cicd-Server ausführen")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="Pipeline ausführen")
    r.add_argument("file", nargs="?", default="pipeline.py")
    r.add_argument("-s", "--step", action="append", help="nur diesen Step (mehrfach möglich)")
    r.add_argument("--no-docker", action="store_true", help="alle Steps direkt auf dem Rechner")
    r.add_argument("--report", action="store_true", help="Run an den Server melden (erscheint in der UI)")
    r.add_argument("--offline", action="store_true", help="Server gar nicht nutzen (auch keine Secrets)")
    r.add_argument("--server"), r.add_argument("--token")
    r.add_argument("-p", "--param", action="append", default=[], metavar="K=V", help="Parameter (ctx.params)")

    s = sub.add_parser("steps", help="Steps und Reihenfolge anzeigen")
    s.add_argument("file", nargs="?", default="pipeline.py")

    lg = sub.add_parser("login", help="Server und Token speichern (~/.config/cicd/config.json)")
    lg.add_argument("server"), lg.add_argument("token")

    ag = sub.add_parser("agent", help="Jobs vom Server abholen und ausführen")
    ag.add_argument("--server"), ag.add_argument("--token")
    ag.add_argument("--once", action="store_true")
    ag.add_argument("--no-docker", action="store_true")
    ag.add_argument("--nomad", type=float, nargs="?", const=10, metavar="SEK",
                    help="nebenher Live-Zustand der Nomad-Cluster melden (alle SEK Sekunden, Standard 10)")
    ag.add_argument("--parallel", type=int, default=3, metavar="N",
                    help="bis zu N Runs gleichzeitig (Standard 3; Release-Pipelines warten auf ihre Dienste)")
    ag.add_argument("--idle", type=float, metavar="SEK", help="beenden, wenn SEK Sekunden lang kein Run kam")

    pv = sub.add_parser("provision", help="Agents bei Bedarf starten (Docker, EC2 oder eigener Provider)")
    pv.add_argument("--server"), pv.add_argument("--token")
    pv.add_argument("--provider", required=True, help="docker, ec2 oder modul:Klasse")
    pv.add_argument("--max", type=int, default=4, help="höchstens so viele Agents (Standard 4)")
    pv.add_argument("--interval", type=float, default=15, metavar="SEK", help="Abfrage-Intervall (Standard 15)")
    pv.add_argument("--agent-server", help="Server-URL, wie die Agents sie erreichen (Standard: --server)")
    pv.add_argument("--opt", action="append", default=[], metavar="K=V", help="Provider-Option (mehrfach)")
    pv.add_argument("--once", action="store_true", help="nur eine Runde")

    a = ap.parse_args(argv)

    if a.cmd == "steps":
        for st in load_pipeline(a.file).describe():
            print(f"{st['name']:<20} {st['image']:<28} needs: {', '.join(st['needs']) or '–'}")
        return 0

    if a.cmd == "login":
        c = Client(a.server, a.token)
        me = c.get("/api/whoami")
        save_config(a.server, a.token)
        print(f"ok, angemeldet als Token {me['name']!r}")
        return 0

    if a.cmd == "run":
        pl = load_pipeline(a.file)
        client = None if a.offline else Client.from_env(a.server, a.token)
        ws = workspace_of(a.file)
        run = Run(pl, ws, client if a.report else None, only=a.step, no_docker=a.no_docker, meta=git_meta(ws),
                  params=dict(x.split("=", 1) for x in a.param))
        if client and not a.report:
            run.secrets.client = client   # Secrets vom Server, Run bleibt lokal
        if run.server_run:
            print(f"[cicd] Run {run.server_run} → {client.server}/#/runs/{run.server_run}")
        return 0 if run.execute() else 1

    if a.cmd == "provision":
        from . import provision
        client = Client.from_env(a.server, a.token)
        if not client:
            sys.exit("Kein Server/Token (cicd login oder CICD_SERVER/CICD_TOKEN)")
        provider = provision.load_provider(a.provider, a.agent_server or client.server,
                                           dict(x.split("=", 1) for x in a.opt))
        print(f"[cicd] Provisioner {a.provider}: bis zu {a.max} Agents für {client.server}", flush=True)
        provision.loop(client, provider, a.max, a.interval, once=a.once)
        return 0

    if a.cmd == "agent":
        client = Client.from_env(a.server, a.token)
        if not client:
            sys.exit("Kein Server/Token (cicd login oder CICD_SERVER/CICD_TOKEN)")
        print(f"[cicd] Agent wartet auf Jobs von {client.server}")
        if a.nomad:
            from . import nomad_watch
            nomad_watch.start(client, a.nomad)
            print(f"[cicd] meldet Nomad-Zustand alle {a.nomad:g} s")
        if a.once:
            job = client.post("/api/agent/claim", {"host": os.uname().nodename})
            if job:
                run_job(client, job, a.no_docker)
            return 0
        print(f"[cicd] bis zu {a.parallel} Runs gleichzeitig")
        state = {"busy": 0, "last": time.monotonic()}
        lock = threading.Lock()

        def worker():
            while True:
                with lock:   # the claim counts as busy, so the idle check never ends a claimed run
                    state["busy"] += 1
                job = None
                try:
                    job = client.post("/api/agent/claim", {"host": os.uname().nodename})
                    if job:
                        run_job(client, job, a.no_docker)
                except Exception as e:   # Server kurz weg: weiter versuchen
                    print(f"[cicd] claim: {e}", flush=True)
                finally:
                    with lock:
                        state["busy"] -= 1
                        if job:
                            state["last"] = time.monotonic()
                if not job:
                    time.sleep(5)
        ts = [threading.Thread(target=worker, daemon=True, name=f"agent-{i}") for i in range(max(1, a.parallel))]
        for t in ts:
            t.start()
            time.sleep(0.5)
        while True:   # worker threads are daemons: returning ends the agent
            time.sleep(1)
            with lock:
                if a.idle and not state["busy"] and time.monotonic() - state["last"] > a.idle:
                    print(f"[cicd] {a.idle:g} s ohne Run, Agent endet", flush=True)
                    return 0


def run_job(client, job, no_docker):
    print(f"[cicd] Run {job['run']}: {job['repo']}@{job['ref']} {job['file']}")
    tmp = tempfile.mkdtemp(prefix="cicd-")
    try:
        if job["repo"].startswith("/") and not job["repo"].endswith(".git"):
            shutil.copytree(job["repo"], tmp, dirs_exist_ok=True, ignore=shutil.ignore_patterns("node_modules", ".venv"))
        else:
            subprocess.run(["git", "clone", "-q", "--depth", "1", "--branch", job["ref"], job["repo"], tmp], check=True)
        pl = load_pipeline(os.path.join(tmp, job["file"]))
        client.post(f"/api/runs/{job['run']}/events", {"events": [], "steps": pl.describe(), "meta": git_meta(tmp)})
        Run(pl, os.path.dirname(os.path.join(tmp, job["file"])), client, server_run=job["run"], no_docker=no_docker,
            params=job.get("params")).execute()
    except Exception as e:
        client.post(f"/api/runs/{job['run']}/events", {"events": [
            {"t": time.time(), "kind": "log", "step": "agent", "text": f"✗ {e}"},
            {"t": time.time(), "kind": "run_end", "status": "failed", "duration": 0}]})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
