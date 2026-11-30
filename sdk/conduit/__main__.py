"""CLI: python -m conduit run|steps|login|agent|provision"""
from __future__ import annotations

import argparse
import base64
import os
import shutil
import subprocess
import signal
import sys
import tempfile
import threading
import time
import urllib.parse

from .client import Client, save_config
from .runner import Run, events_path, git_meta, load_pipeline, workspace_of


def main(argv=None):
    ap = argparse.ArgumentParser(prog="conduit", description="Run Python pipelines locally or through the conduit server")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run a pipeline")
    r.add_argument("file", nargs="?", default="pipeline.py")
    r.add_argument("-s", "--step", action="append", help="only this step (repeatable)")
    r.add_argument("--no-docker", action="store_true", help="run all steps directly on this machine")
    r.add_argument("--report", action="store_true", help="report the run to the server (shows up in the UI)")
    r.add_argument("--offline", action="store_true", help="don't use the server at all (no secrets either)")
    r.add_argument("--server"), r.add_argument("--token")
    r.add_argument("-p", "--param", action="append", default=[], metavar="K=V", help="parameter (ctx.params)")

    s = sub.add_parser("steps", help="show the steps and their order")
    s.add_argument("file", nargs="?", default="pipeline.py")

    lg = sub.add_parser("login", help="save server and token (~/.config/conduit/config.json)")
    lg.add_argument("server"), lg.add_argument("token")

    ag = sub.add_parser("agent", help="pick up jobs from the server and run them")
    ag.add_argument("--server"), ag.add_argument("--token")
    ag.add_argument("--once", action="store_true")
    ag.add_argument("--no-docker", action="store_true")
    ag.add_argument("--nomad", type=float, nargs="?", const=10, metavar="SEC",
                    help="also report the live state of the Nomad clusters (every SEC seconds, default 10)")
    ag.add_argument("--parallel", type=int, default=3, metavar="N",
                    help="up to N runs at once (default 3; release pipelines wait for their services)")
    ag.add_argument("--labels", default=os.environ.get("CONDUIT_AGENT_LABELS", ""), metavar="A,B",
                    help="labels of this agent (e.g. docker,arm64); it only takes jobs whose labels it all has")
    ag.add_argument("--idle", type=float, metavar="SEC", help="exit when no run arrived for SEC seconds")

    tr = sub.add_parser("trigger", help="start a pipeline on the server (token needs it in its trigger scope)")
    tr.add_argument("pipeline"), tr.add_argument("--server"), tr.add_argument("--token")
    tr.add_argument("-p", "--param", action="append", default=[], metavar="K=V", help="parameter (repeatable)")
    tr.add_argument("--wait", action="store_true", help="wait for the result; exit code 0 only on success")

    pv = sub.add_parser("provision", help="start agents on demand (Docker, EC2 or a custom provider)")
    pv.add_argument("--server"), pv.add_argument("--token")
    pv.add_argument("--provider", required=True, help="docker, ec2, nomad or module:Class")
    pv.add_argument("--max", type=int, default=4, help="at most this many agents (default 4)")
    pv.add_argument("--interval", type=float, default=15, metavar="SEC", help="polling interval (default 15)")
    pv.add_argument("--agent-server", help="server URL as the agents reach it (default: --server)")
    pv.add_argument("--opt", action="append", default=[], metavar="K=V", help="provider option (repeatable)")
    pv.add_argument("--once", action="store_true", help="a single round only")

    a = ap.parse_args(argv)

    if a.cmd == "steps":
        for st in load_pipeline(a.file).describe():
            print(f"{st['name']:<20} {st['image']:<28} needs: {', '.join(st['needs']) or '–'}")
        return 0

    if a.cmd == "login":
        c = Client(a.server, a.token)
        me = c.get("/api/whoami")
        save_config(a.server, a.token)
        print(f"ok, signed in as token {me['name']!r}")
        return 0

    if a.cmd == "run":
        pl = load_pipeline(a.file)
        client = None if a.offline else Client.from_env(a.server, a.token)
        ws = workspace_of(a.file)
        run = Run(pl, ws, client if a.report else None, only=a.step, no_docker=a.no_docker, meta=git_meta(ws),
                  params=dict(x.split("=", 1) for x in a.param))
        if client and not a.report:
            run.secrets.client = client   # secrets from the server, the run stays local
        if run.server_run:
            print(f"[conduit] Run {run.server_run} → {client.server}/#/runs/{run.server_run}")
        return 0 if run.execute() else 1

    if a.cmd == "trigger":
        return trigger(a)

    if a.cmd == "provision":
        from . import provision
        client = Client.from_env(a.server, a.token)
        if not client:
            sys.exit("no server/token (conduit login or CONDUIT_SERVER/CONDUIT_TOKEN)")
        provider = provision.load_provider(a.provider, a.agent_server or client.server,
                                           dict(x.split("=", 1) for x in a.opt))
        print(f"[conduit] Provisioner {a.provider}: up to {a.max} agents for {client.server}", flush=True)
        provision.loop(client, provider, a.max, a.interval, once=a.once)
        return 0

    if a.cmd == "agent":
        client = Client.from_env(a.server, a.token)
        if not client:
            sys.exit("no server/token (conduit login or CONDUIT_SERVER/CONDUIT_TOKEN)")
        labels = sorted({x.strip().lower() for x in a.labels.split(",") if x.strip()})
        claim_body = {"host": AGENT_NAME, "labels": labels}
        print(f"[conduit] agent waiting for jobs from {client.server}" + (f", labels {','.join(labels)}" if labels else ""))
        from . import nomad_steps
        if nomad_steps.enabled():
            print(f"[conduit] step containers as Nomad jobs on {nomad_steps.ADDR} (namespace {nomad_steps.NAMESPACE}"
                  + (f", node {nomad_steps.NODE[:8]})" if nomad_steps.NODE else
                     "); CONDUIT_STEPS_NOMAD_NODE is not set: with several Nomad clients a step can land on another"
                     " node, where this agent cannot reach its container"))
            nomad_steps.sweep()
        if a.nomad:
            from . import nomad_watch
            nomad_watch.start(client, a.nomad)
            print(f"[conduit] reporting Nomad state every {a.nomad:g} s")
        if a.once:
            job = client.post("/api/agent/claim", claim_body)
            if job:
                run_job(client, job, a.no_docker)
            return 0
        print(f"[conduit] up to {a.parallel} runs at once")
        state = {"busy": 0, "last": time.monotonic()}
        lock = threading.Lock()
        wake, live = threading.Event(), threading.Event()   # live = stream connected, polling slows down

        def listen():
            """Live channel: claim at once on 'job', abort on 'cancel'. Polling stays as the fallback."""
            from .runner import ACTIVE
            delay = 5
            while True:
                try:
                    for ev, data in client.stream("/api/agent/stream?host=" + urllib.parse.quote(AGENT_NAME)):
                        if not live.is_set():
                            print("[conduit] live channel connected", flush=True)
                            live.set()
                        delay = 5
                        if ev == "job":
                            wake.set()
                        elif ev == "cancel":
                            for rid in data:
                                if rid in ACTIVE:
                                    ACTIVE[rid].cancel.set()
                    why = "closed by the server"
                except Exception as e:
                    why = str(e)
                if live.is_set():
                    print(f"[conduit] live channel lost ({why}), polling until it is back", flush=True)
                live.clear()
                time.sleep(delay)
                delay = min(delay * 2, 60)
        threading.Thread(target=listen, daemon=True, name="agent-stream").start()

        stopping = threading.Event()

        def stop(sig, _frame):
            # Nomad/Docker stop (e.g. the self-deploy replacing this agent): take no new runs, finish the current ones
            if not stopping.is_set():
                print(f"[conduit] signal {sig}: no new runs, exiting once the current ones are done", flush=True)
            stopping.set()
            wake.set()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, stop)

        def worker():
            while True:
                with lock:   # the claim counts as busy, so the idle check never ends a claimed run
                    if stopping.is_set():
                        return
                    state["busy"] += 1
                job = None
                try:
                    job = client.post("/api/agent/claim", claim_body)
                    if job:
                        run_job(client, job, a.no_docker)
                except Exception as e:   # server briefly gone: keep trying
                    print(f"[conduit] claim: {e}", flush=True)
                finally:
                    with lock:
                        state["busy"] -= 1
                        if job:
                            state["last"] = time.monotonic()
                if not job:   # wait for the next 'job' event; poll anyway (rarely while the stream is up)
                    if wake.wait(30 if live.is_set() else 5):
                        wake.clear()
        ts = [threading.Thread(target=worker, daemon=True, name=f"agent-{i}") for i in range(max(1, a.parallel))]
        for t in ts:
            t.start()
            time.sleep(0.5)
        while True:   # worker threads are daemons: returning ends the agent
            time.sleep(1)
            with lock:
                if stopping.is_set() and not state["busy"]:
                    print("[conduit] agent stopped", flush=True)
                    return 0
                if a.idle and not state["busy"] and time.monotonic() - state["last"] > a.idle:
                    print(f"[conduit] {a.idle:g} s without a run, agent exits", flush=True)
                    return 0


AGENT_NAME = os.environ.get("CONDUIT_AGENT_NAME") or os.uname().nodename   # unique per agent if several share a host


def git_auth_env(client, job, auth_dir) -> dict | None:
    """Environment for git with the job's credentials (secret ``git_secret``): an SSH private key, or an HTTPS
    access token (sent as Basic auth with user x-access-token, works for GitHub; GitLab/Gitea accept any user), or
    a username/password secret (type ``login``, value ``user:password``) sent as Basic auth."""
    name = job.get("git_secret")
    if not name:
        return None
    got = client.get(f"/api/secrets/{name}?run={job['run']}")
    value, kind = got["value"], got.get("type") or ""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    if value.lstrip().startswith("-----BEGIN"):
        os.makedirs(auth_dir, mode=0o700)
        key = os.path.join(auth_dir, "key")
        with open(os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(value.strip() + "\n")   # ssh refuses keys without the final newline
        # The host key is accepted on first contact (no known_hosts in the agent image): protects the key, not the host.
        env["GIT_SSH_COMMAND"] = (f"ssh -i {key} -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=accept-new "
                                  f"-o UserKnownHostsFile={os.path.join(auth_dir, 'known_hosts')}")
    else:   # via the environment, not -c: the token stays out of the process list
        auth = base64.b64encode((value.strip() if kind == "login" else f"x-access-token:{value.strip()}").encode()).decode()
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.extraHeader", GIT_CONFIG_VALUE_0=f"Authorization: Basic {auth}")
    return env


def _git(args, job=None, **kw):
    """git with its error output in the exception, so a failed clone/fetch shows the reason in the run, not only
    on the agent's console."""
    r = subprocess.run(["git", *args], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, **kw)
    if r.returncode:
        err = r.stderr.strip() or f"exit code {r.returncode}"
        if job and "Host key verification failed" in err and not job.get("git_secret"):
            err += ("\nThe repository is cloned over SSH, but the job has no Git credentials: set an SSH private key"
                    " secret (e.g. a read-only access key of the repository) in the job's settings.")
        raise RuntimeError(f"git {args[0]} failed:\n{err}")


def run_job(client, job, no_docker):
    print(f"[conduit] Run {job['run']}: {job['repo']}@{job['ref']} {job['file']}")
    tmp = tempfile.mkdtemp(prefix="conduit-")
    ev = events_path(job["run"], job.get("attempt"))
    beat = threading.Event()   # sign of life while cloning; the run's reporter takes over afterwards

    def heartbeat():
        while not beat.wait(5):
            try:
                client.post(ev, {"events": []})
            except Exception:
                pass
    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        if job["repo"].startswith("/") and not job["repo"].endswith(".git"):
            shutil.copytree(job["repo"], tmp, dirs_exist_ok=True, ignore=shutil.ignore_patterns("node_modules", ".venv"))
        else:
            env = git_auth_env(client, job, tmp + "-auth")
            _git(["clone", "-q", "--depth", "1", "--branch", job["ref"], job["repo"], tmp], job, env=env)
            if job.get("sha"):   # re-run: the commit of the original run, even if the branch moved on
                head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp, capture_output=True, text=True).stdout.strip()
                if head != job["sha"]:
                    _git(["fetch", "-q", "--depth", "1", "origin", job["sha"]], job, cwd=tmp, env=env)
                    _git(["checkout", "-q", "FETCH_HEAD"], cwd=tmp)
        pl = load_pipeline(os.path.join(tmp, job["file"]))
        client.post(ev, {"events": [], "steps": pl.describe(), "meta": git_meta(tmp), "params": pl.params})
        beat.set()
        if job.get("scan"):   # only report steps and parameters
            client.post(ev, {"events": [
                {"t": time.time(), "kind": "log", "step": "agent", "text": f"scanned: {len(pl.steps)} steps, {len(pl.params)} parameters"},
                {"t": time.time(), "kind": "run_end", "status": "success", "duration": 0}]})
            return
        Run(pl, os.path.dirname(os.path.join(tmp, job["file"])), client, server_run=job["run"], no_docker=no_docker,
            params=job.get("params"), attempt=job.get("attempt"), skip=job.get("skip"),
            rerun_number=job.get("rerun_number"), vars=job.get("vars"), number=job.get("number"), ref=job["ref"],
            promotion=job.get("promotion")).execute()
    except Exception as e:
        lines = str(e).splitlines() or [type(e).__name__]
        client.post(ev, {"events": [
            *({"t": time.time(), "kind": "log", "step": "agent", "text": ("✗ " if i == 0 else "  ") + ln} for i, ln in enumerate(lines)),
            {"t": time.time(), "kind": "run_end", "status": "failed", "duration": 0}]})
    finally:
        beat.set()
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(tmp + "-auth", ignore_errors=True)   # SSH key of the clone, if any




def trigger(a) -> int:
    import time
    client = Client.from_env(a.server, a.token)
    if not client:
        sys.exit("no server/token (conduit login or CONDUIT_SERVER/CONDUIT_TOKEN)")
    bad = [p for p in a.param if "=" not in p]
    if bad:
        sys.exit(f"parameters must be K=V: {', '.join(bad)}")
    job = next((j for j in client.get("/api/jobs") if j["name"] == a.pipeline), None)
    if not job:
        sys.exit(f"no pipeline {a.pipeline!r}")
    try:
        rid = client.post(f"/api/jobs/{job['id']}/trigger", {"params": dict(p.split("=", 1) for p in a.param)})["id"]
    except RuntimeError as e:
        sys.exit(str(e))
    print(f"{a.pipeline}: {client.server}/#/runs/{rid}", flush=True)
    if not a.wait:
        return 0
    status = None
    while status not in ("success", "failed", "cancelled"):
        time.sleep(3)
        r = client.get(f"/api/runs/{rid}")
        if r["status"] != status:
            status = r["status"]
            print(f"{a.pipeline} #{r.get('number')}: {status}", flush=True)
    return 0 if status == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
