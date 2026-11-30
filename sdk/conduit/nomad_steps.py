"""Step containers and services as Nomad batch jobs, so they show up (with CPU/memory) in Nomad.

Turned on with ``CONDUIT_STEPS_NOMAD=http://nomad:4646`` on the agent (token: ``CONDUIT_STEPS_NOMAD_TOKEN`` or
``CONDUIT_STEPS_NOMAD_TOKEN_FILE``). Nomad starts the container; the agent then talks to it with ``docker exec``
exactly as before, so the agent and the Nomad client must share one Docker daemon (and the Docker driver needs
``volumes { enabled = true }`` for the workspace bind mount). One job per container: ``ci-<run>-<n>``, meta
``conduit_run``, ``conduit_pipeline``, ``conduit_host``. ``CONDUIT_STEPS_NOMAD_NODE`` (the agent's Nomad node ID,
``${node.unique.id}`` in the agent's job file) pins the jobs to the agent's node: on another node its Docker daemon
would not see the container. Environment of services goes into a Nomad Variable of the
job (rendered with ``env = true``), never into the job spec.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ADDR = os.environ.get("CONDUIT_STEPS_NOMAD", "").rstrip("/")
NAMESPACE = os.environ.get("CONDUIT_STEPS_NOMAD_NAMESPACE", "default")
CPU = int(os.environ.get("CONDUIT_STEPS_CPU", 1000))         # MHz, what Nomad reserves (not a hard limit)
MEMORY = int(os.environ.get("CONDUIT_STEPS_MEMORY", 4096))   # MB, hard limit of the container
# Smaller defaults per image, so light steps fit next to the builds (the rest: CPU / MEMORY). An entry is a
# repository (any tag) or repository:tag, matched with any registry prefix (a mirror's ".../amazon/aws-cli:2.x" too).
# CONDUIT_STEPS_SIZES replaces the table: "amazon/aws-cli=250/512,maven=2000/4096" (MHz/MB).
SIZES = {"amazon/aws-cli": (250, 512), "hashicorp/nomad": (250, 512),   # CLIs: a few API calls
         "node:22-alpine": (1000, 2048),                                 # kit.NODE_IMAGE: the Apidog CLI
         "maven": (2000, 4096), "snyk/snyk:maven-3-jdk-21": (2000, 4096)}  # Maven builds, Snyk's mvn dependency:tree
if os.environ.get("CONDUIT_STEPS_SIZES"):
    SIZES = {k.strip(): tuple(int(x) for x in v.split("/")) for k, v in
             (e.split("=") for e in os.environ["CONDUIT_STEPS_SIZES"].split(",") if e.strip())}
START_TIMEOUT = 600                                            # pulling a big image can take a while
NODE = os.environ.get("CONDUIT_STEPS_NOMAD_NODE", "")            # Nomad node ID of the agent: step jobs run there
HOST = os.environ.get("CONDUIT_AGENT_NAME") or os.uname().nodename   # sweep() only removes this agent's jobs


def enabled() -> bool:
    return bool(ADDR)


def _token() -> str:
    t = os.environ.get("CONDUIT_STEPS_NOMAD_TOKEN", "")
    f = os.environ.get("CONDUIT_STEPS_NOMAD_TOKEN_FILE", "")
    return t or (Path(f).read_text().strip() if f and Path(f).exists() else "")


def _api(method, path, body=None, **q):
    q = {"namespace": NAMESPACE, **q}
    req = urllib.request.Request(f"{ADDR}{path}?{urllib.parse.urlencode(q)}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Nomad-Token": _token(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Nomad {method} {path}: HTTP {e.code} {e.read().decode(errors='replace').strip()[:300]}")


def _env_template(job_id):
    path = f"nomad/jobs/{job_id}"
    return {"DestPath": "secrets/env", "Envvars": True, "ChangeMode": "noop", "EmbeddedTmpl": (
        '{{- with nomadVar "' + path + '" }}{{ range $k, $v := . }}\n{{ $k }}={{ $v | toJSON }}{{ end }}{{ end }}\n')}


def size(image: str) -> tuple[int, int]:
    """(MHz, MB) for an image: its SIZES entry (repository:tag before repository), else CPU / MEMORY."""
    ref = image.split("@")[0]
    head, _, last = ref.rpartition("/")
    name, _, tag = last.partition(":")
    repo = (head + "/" if head else "") + name
    for key in ([f"{repo}:{tag}"] if tag else []) + [repo]:
        for k, v in SIZES.items():
            if key == k or key.endswith("/" + k):
                return v
    return CPU, MEMORY


def resources(image: str, memory=None) -> dict:
    """Nomad resources of a container: a step's ``memory`` wins over the image's size."""
    cpu, mem = size(image)
    return {"CPU": cpu, "MemoryMB": memory or mem}


def start(run, job_id: str, image: str, *, args=None, entrypoint=None, mounts=(), aliases=(), env=None,
          kind="step", memory=None) -> str:
    """Submits the job, waits until its container runs and returns the Docker container ID. ``memory`` (MB): the
    container's limit and what Nomad reserves for it, default from SIZES or CONDUIT_STEPS_MEMORY."""
    if env:
        _api("PUT", f"/v1/var/nomad/jobs/{job_id}", {"Namespace": NAMESPACE, "Path": f"nomad/jobs/{job_id}",
                                                     "Items": {k: str(v) for k, v in env.items()}})
    config = {"image": image, "network_mode": run.network(), "labels": [{"conduit.run": run.tag, "conduit.job": job_id}],   # JSON block: list of maps
              "mount": [dict(m) for m in mounts]}
    if aliases:
        config["network_aliases"] = list(aliases)
    if entrypoint:
        config["entrypoint"] = list(entrypoint)
    if args:
        config["args"] = [str(a) for a in args]
    task = {"Name": kind, "Driver": "docker", "Config": config, "KillTimeout": 5_000_000_000,
            "Resources": resources(image, memory), "Templates": [_env_template(job_id)] if env else []}
    job = {"ID": job_id, "Name": job_id, "Type": "batch", "Namespace": NAMESPACE, "Datacenters": ["*"],
           "Meta": {"conduit_run": run.server_run or "", "conduit_pipeline": run.pipeline.name,
                    "conduit_host": HOST, "conduit_kind": kind, "conduit_image": image},
           **({"Constraints": [{"LTarget": "${node.unique.id}", "RTarget": NODE, "Operand": "="}]} if NODE else {}),
           "TaskGroups": [{"Name": kind, "Count": 1, "Tasks": [task],
                           "RestartPolicy": {"Attempts": 0, "Mode": "fail"},
                           "ReschedulePolicy": {"Attempts": 0, "Unlimited": False}}]}
    _api("PUT", "/v1/jobs", {"Job": job})
    deadline = time.time() + START_TIMEOUT
    while True:
        allocs = _api("GET", f"/v1/job/{job_id}/allocations") or []
        a = allocs[0] if allocs else None
        if a and a["ClientStatus"] in ("failed", "complete", "lost"):
            stop(job_id)
            raise RuntimeError(f"Nomad job {job_id}: {a['ClientStatus']}: {_why(a)}")
        if a and a["ClientStatus"] == "running":
            cid = subprocess.run(["docker", "ps", "-q", "--filter", f"label=conduit.job={job_id}"],
                                 capture_output=True, text=True).stdout.split()
            if cid:
                return cid[0]
        if time.time() > deadline:
            why = _why(a) if a else ("not placed (no capacity on the agent's node? check `nomad job status`)" if NODE
                                     else "not placed (no capacity? check `nomad job status`)")
            stop(job_id)
            raise RuntimeError(f"Nomad job {job_id} not running after {START_TIMEOUT}s: {why}")
        time.sleep(1)


def nomad_env(cid: str) -> list[str]:
    """Names of the NOMAD_* variables Nomad put into the container (the step must not inherit them)."""
    out = subprocess.run(["docker", "inspect", "-f", "{{range .Config.Env}}{{println .}}{{end}}", cid],
                         capture_output=True, text=True).stdout
    return sorted({line.split("=", 1)[0] for line in out.splitlines() if line.startswith("NOMAD_")})


def _why(alloc) -> str:
    events = [e for t in (alloc.get("TaskStates") or {}).values() for e in t.get("Events") or []]
    return "; ".join(e.get("DisplayMessage") or e.get("Type", "") for e in events[-3:]) or alloc["ClientStatus"]


def stop(job_id: str):
    for path in (f"/v1/job/{job_id}", f"/v1/var/nomad/jobs/{job_id}"):
        try:
            _api("DELETE", path, **({"purge": "true"} if "/job/" in path else {}))
        except Exception:
            pass   # already gone; the variable only exists for services with env


def sweep():
    """At agent start: purge jobs this host left behind (agent killed mid-run)."""
    try:
        jobs = _api("GET", "/v1/jobs", prefix="ci-") or []
    except Exception as e:
        print(f"[conduit] Nomad steps: {e}", flush=True)
        return
    n = 0
    for j in jobs:
        full = _api("GET", f"/v1/job/{j['ID']}") or {}
        if (full.get("Meta") or {}).get("conduit_host") == HOST:
            stop(j["ID"])
            n += 1
    if n:
        print(f"[conduit] Nomad steps: removed {n} leftover job(s)", flush=True)
