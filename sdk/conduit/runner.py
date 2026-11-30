"""Runs a pipeline: locally (terminal) and/or reporting to the server.

Container model: per image, **one** container runs for the whole run (``sleep infinity``),
and ``ctx.sh`` does ``docker exec`` in it. Steps with the same image therefore share the container
("whole build in one image"), steps with their own image get their own ("step by step").
The workspace (project folder) is mounted at ``/workspace`` in every container.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import signal
import urllib.parse
import urllib.request
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from . import nomad_steps, testreport
from .client import Client
from .pipeline import Pipeline, StepFailed, StepUnstable

TONES = {"ok", "warn", "err", "info"}


def load_pipeline(path: str) -> Pipeline:
    path = os.path.abspath(path)
    spec = importlib.util.spec_from_file_location("conduit_user_pipeline", path)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, os.path.dirname(path))
    spec.loader.exec_module(mod)
    found = [v for v in vars(mod).values() if isinstance(v, Pipeline)]
    if len(found) != 1:
        raise SystemExit(f"{path}: expected exactly one pipeline, found: {len(found)}")
    return found[0]


PAUSE_AFTER = float(os.environ.get("CONDUIT_PAUSE_AFTER", 30))   # s without a successful report -> pause the run
GIVE_UP_AFTER = float(os.environ.get("CONDUIT_GIVE_UP_AFTER", 3600))   # s offline -> abort the paused run locally
ACTIVE: dict[str, "Reporter"] = {}   # run id -> reporter of runs in this process (the agent stream aborts them)


def events_path(run_id, attempt=None) -> str:
    """The attempt lets the server refuse a lost agent that comes back after its run was re-queued."""
    return f"/api/runs/{run_id}/events" + (f"?attempt={int(attempt)}" if attempt else "")


class Reporter:
    """Prints events to the terminal and sends them to the server in batches (if connected)."""

    COLORS = {"ok": "32", "err": "31", "warn": "33", "info": "36", "skip": "90"}

    def __init__(self, client: Client | None, run_id: str | None, quiet=False, attempt: int | None = None):
        self.client, self.run_id, self.quiet = client, run_id, quiet
        self.path = events_path(run_id, attempt)
        self.buf, self.lock = [], threading.Lock()
        self.masks: list[str] = []
        self.color = sys.stdout.isatty()
        self._stop = threading.Event()
        self.cancel = threading.Event()   # set when someone aborts the run in the UI
        self._last_post = 0.0
        self._ok_at = time.time()          # last successful report
        self._emitted = self._acked = 0    # events queued for / accepted by the server (in order)
        self.offline = threading.Event()   # set while the run is paused because the server is unreachable
        self.on_offline = self.on_online = None   # callbacks of the Run (pause/resume containers)
        if client and run_id:
            ACTIVE[run_id] = self
            self.t = threading.Thread(target=self._pump, daemon=True)
            self.t.start()

    def mask(self, text: str) -> str:
        for m in self.masks:
            if m:
                text = text.replace(m, "•••")
        return text

    def _c(self, tone, s):
        return f"\x1b[{self.COLORS.get(tone, '0')}m{s}\x1b[0m" if self.color else s

    def emit(self, kind: str, **data):
        if "text" in data:
            data["text"] = self.mask(data["text"])
        ev = {"t": time.time(), "kind": kind, **data}
        if not self.quiet:
            try:
                self._print(ev)
            except OSError:  # terminal/pipe gone: the run continues, and so does reporting to the server
                self.quiet = True
        if self.client and self.run_id:
            with self.lock:
                self.buf.append(ev)
                self._emitted += 1
                return self._emitted

    def _print(self, ev):
        k = ev["kind"]
        if k == "log":
            print(f"  {self._c('skip', ev['step'] + ' │')} {ev['text']}", flush=True)
        elif k == "step_start":
            print(self._c("info", f"▶ {ev['step']}") + self._c("skip", f"  [{ev.get('image')}]"), flush=True)
        elif k == "step_end":
            tone = {"success": "ok", "failed": "err", "skipped": "skip", "allowed_failure": "warn", "cancelled": "skip"}[ev["status"]]
            print(self._c(tone, f"■ {ev['step']}: {ev['status']} ({ev.get('duration', 0):.1f}s)"), flush=True)
        elif k == "ui" and ev["widget"].get("type") != "theme":
            w = ev["widget"]
            val = (" · ".join(f"{k} {n}" for k, n in w["counts"].items()) if w.get("type") == "findings"
                   else w.get("value", w.get("text", "")))
            print(self._c("warn", f"  ◆ {w.get('type')}: {w.get('label', '')} {val}"), flush=True)
        elif k == "run_end":
            print(self._c("ok" if ev["status"] == "success" else "err", f"\nRun {ev['status']} in {ev['duration']:.1f}s"), flush=True)

    def _pump(self):
        while not self._stop.wait(1.0):
            self.flush()

    def flush(self):
        with self.lock:
            batch, self.buf = self.buf, []
        if batch or time.time() - self._last_post > 3:   # empty posts too, so an abort arrives during quiet steps
            self._last_post = time.time()
            try:
                r = self.client.post(self.path, {"events": batch}, timeout=10)
            except Exception as e:  # server gone: keep the events, pause the run after PAUSE_AFTER
                with self.lock:
                    self.buf[:0] = batch   # in order; the run is paused soon, so this stays small
                print(f"[conduit] reporting to the server failed: {e}", file=sys.stderr)
                self._check_offline()
                return
            self._ok_at = time.time()
            with self.lock:
                self._acked += len(batch)
            if isinstance(r, dict) and r.get("cancel"):
                self.cancel.set()   # before resuming: an aborted or reaped run is removed, not continued
            if self.offline.is_set():
                self.offline.clear()
                print("[conduit] server reachable again" + (", run was aborted" if self.cancel.is_set() else ", resuming"),
                      flush=True)
                if self.on_online:
                    self.on_online(self.cancel.is_set())

    def wait_acked(self, n: int | None, timeout: float = 60) -> bool:
        """True once the server has stored event number ``n`` (from emit); always True without a server."""
        end = time.time() + timeout
        while n and self._acked < n:
            if time.time() > end or self.cancel.is_set():
                return False
            time.sleep(0.2)
        return True

    def _check_offline(self):
        gone = time.time() - self._ok_at
        if gone > PAUSE_AFTER and not self.offline.is_set():
            self.offline.set()
            print(f"[conduit] server unreachable for {gone:.0f} s, pausing the run", flush=True)
            self.emit("log", step="conduit", text=f"⏸ server unreachable for {gone:.0f} s: run paused, no new steps")
            if self.on_offline:
                self.on_offline()
        elif gone > GIVE_UP_AFTER and not self.cancel.is_set():
            self.emit("log", step="conduit", text=f"✗ server unreachable for {gone:.0f} s: giving up")
            self.cancel.set()

    def close(self):
        self._stop.set()
        ACTIVE.pop(self.run_id, None)
        if self.client and self.run_id:
            self.flush()


class UI:
    """Widgets the pipeline writes into the run view of the web UI."""

    def __init__(self, ctx):
        self.ctx = ctx

    def _w(self, **w):
        if w.get("tone", "info") not in TONES:
            raise ValueError(f"tone must be one of {sorted(TONES)}")
        w["step"] = self.ctx.step
        self.ctx.reporter.emit("ui", widget=w)

    def badge(self, label, value, tone="info"):
        self._w(type="badge", label=str(label), value=str(value), tone=tone)

    def metric(self, label, value, unit="", tone="info"):
        self._w(type="metric", label=str(label), value=value, unit=unit, tone=tone)

    def link(self, label, url):
        self._w(type="link", label=str(label), value=str(url), tone="info")

    def markdown(self, text, label=""):
        self._w(type="markdown", label=label, text=str(text), tone="info")

    def table(self, label, rows: list[dict]):
        self._w(type="table", label=str(label), rows=rows[:200], tone="info")

    def findings(self, label, counts: dict, rows: list[dict], tone="info"):
        """Scanner result as one card: total plus a coloured badge per severity (``counts``, e.g.
        ``{"critical": 2, "high": 5, "medium": 0, "low": 1}``); a click opens ``rows`` (a ``Severity`` column gets
        coloured) in a side panel."""
        self._w(type="findings", label=str(label), counts={str(k): int(v) for k, v in counts.items()},
                rows=rows[:200], tone=tone)

    def progress(self, label, value: float, tone="info"):
        self._w(type="progress", label=str(label), value=max(0.0, min(1.0, float(value))), tone=tone)

    def theme(self, accent: str | None = None, title: str | None = None):
        """Customises the run view (accent colour as a CSS colour, title)."""
        self._w(type="theme", accent=accent, title=title, tone="info")


SECRET_DIR = ".conduit-secrets"   # ctx.secret_file(), removed at the end of a run


class Context:
    def __init__(self, run, step):
        self.run, self.step_obj, self.step = run, step, step.name
        self.reporter = run.reporter
        self.ui = UI(self)
        self.workspace = run.workspace
        self.env = dict(run.pipeline.env)
        self.vars = run.vars      # free-form storage, passed on from step to step
        self.local = run.server_run is None
        self.server = run.client.server if run.client else None   # URL of the server this run reports to
        self.params = dict(run.params)   # parameters of the run (e.g. from ctx.trigger of a release pipeline)
        self.number = run.number          # build number on the server (None locally)
        self.branch = run.branch          # branch the run builds (None on a detached checkout)
        self.sha = run.git.get("sha")     # commit of the checkout

    def log(self, text):
        for line in str(text).splitlines() or [""]:
            self.reporter.emit("log", step=self.step, text=line)

    def secret(self, name: str) -> str:
        v = self.run.secrets.get(name)
        self.reporter.masks.append(v)
        return v

    def secret_file(self, name: str) -> str:
        """A secret written to a file (mode 600) in the workspace, e.g. a Maven ``settings.xml``: returns its path
        relative to the workspace (the working directory of ``ctx.sh`` on the host and in containers).
        Deleted when the run ends. Its lines are not masked: do not print the file."""
        return self.write_secret_file(name, self.run.secrets.get(name))

    def write_secret_file(self, name: str, v: str) -> str:
        """Like ``secret_file`` for a value the step made itself (e.g. an OIDC token)."""
        d = os.path.join(self.workspace, SECRET_DIR)
        os.makedirs(d, mode=0o700, exist_ok=True)
        path = os.path.join(d, name)
        tmp = path + ".tmp"   # replaced atomically: a reader (e.g. an AWS SDK re-reading a token) never sees half a file
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            f.write(v)
        os.chmod(tmp, 0o644 if not self.run.no_docker else 0o600)   # steps may run as another user in containers
        os.replace(tmp, path)
        return f"{SECRET_DIR}/{name}"

    def id_token(self, audience: str, environment: str | None = None, ttl: int | None = None) -> str:
        """Short-lived OIDC token (JWT) signed by the server, for cloud web identity federation (AWS
        AssumeRoleWithWebIdentity, GCP, Azure). Only for runs an agent claimed, while this step runs.
        ``environment`` (e.g. "prod") lands in ``sub`` and needs a ``ctx.approve`` in this step first."""
        c = self.run.client
        if not c or not self.run.server_run:
            raise StepFailed("ctx.id_token needs the server (a run started by an agent)")
        self.reporter.flush()   # the server must know that this step is running (and approved)
        body = {"step": self.step, "audience": audience, **({"environment": environment} if environment else {}),
                **({"ttl": ttl} if ttl else {})}
        try:
            t = c.post(f"/api/runs/{self.run.server_run}/id-token", body)
        except RuntimeError as e:
            raise StepFailed(f"OIDC token refused: {e}") from None
        self.reporter.masks.append(t["token"])
        return t["token"]

    def path(self, rel: str, image: str | None = None) -> str:
        """Absolute path of a workspace file as ``ctx.sh(..., image=image)`` sees it (``/workspace/...`` in containers)."""
        image = image or self.step_obj.image or self.run.pipeline.image or "host"
        root = self.workspace if self.run.no_docker or image == "host" else "/workspace"
        return f"{root}/{rel}"

    def login(self, name: str) -> tuple[str, str]:
        """A username/password secret (stored as ``user:password``) → (user, password); the password is masked."""
        user, _, pw = self.secret(name).partition(":")
        self.reporter.masks.append(pw)
        return user, pw

    def trigger(self, *jobs: str, params: dict | None = None, wait: bool = True, timeout: float = 3600) -> dict:
        """Starts the pipelines (jobs) ``jobs`` on the server, all at once, and waits for all of them.
        Returns {job: status}; raises StepFailed if one does not end with ``success``."""
        c = self.run.client
        if not c:
            raise StepFailed("ctx.trigger needs the server (agent or --report)")
        runs = {}
        for j in jobs:
            runs[j] = c.post("/api/trigger", {"job": j, "params": params or {}, "parent": self.run.server_run})["id"]
            self.log(f"→ {j} started (run {runs[j]}){' with ' + str(params) if params else ''}")
        self.ui.table("Triggered pipelines", [{"Pipeline": j, "Run": f"#/runs/{r}"} for j, r in runs.items()])
        if not wait:
            return runs
        res, t0 = {}, time.time()
        while len(res) < len(runs):
            if time.time() - t0 > timeout:
                raise StepFailed(f"timed out waiting for {', '.join(set(runs) - set(res))}")
            time.sleep(3)
            for j, r in runs.items():
                if j not in res:
                    st = c.get(f"/api/runs/{r}")["status"]
                    if st in ("success", "failed", "cancelled"):
                        res[j] = st
                        self.log(f"{'✓' if st == 'success' else '✗'} {j}: {st}")
        bad = [j for j, st in res.items() if st != "success"]
        if bad:
            raise StepFailed(f"Failed: {', '.join(bad)}")
        return res

    def approve(self, message: str = "Approve this step?", timeout: float = 86400, auto=False) -> str:
        """Button press: waits until a human approves in the UI (returns their name) or rejects (StepFailed).
        ``auto`` (bool, reason string or callable(ctx)): the pipeline approves itself when it is truthy, if the
        workspace allows it (``auto_approve``); otherwise a human still decides.
        Locally without a server: only with CONDUIT_APPROVE=1 or a truthy ``auto``."""
        auto = auto(self) if callable(auto) else auto
        auto = (auto if isinstance(auto, str) else "pipeline") if auto else None
        c = self.run.client
        if not c or not self.run.server_run:
            if auto:
                self.log(f"auto-approved locally: {auto}")
                return f"auto: {auto}"
            if os.environ.get("CONDUIT_APPROVE") == "1":
                self.log("approved locally via CONDUIT_APPROVE=1")
                return "local"
            raise StepFailed("approval required: run locally with CONDUIT_APPROVE=1")
        self.reporter.emit("approval", step=self.step, message=message, **({"auto": auto} if auto else {}))
        self.reporter.flush()
        self.log(f"⏸ awaiting approval: {message}")
        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(3)
            try:
                a = c.get(f"/api/runs/{self.run.server_run}/approvals/{self.step}")
            except RuntimeError:
                continue   # event not processed yet
            if a["status"] == "approved":
                self.log(f"✓ approved by {a['by']}")
                self.ui.badge("Approval", a["by"], tone="ok")
                return a["by"]
            if a["status"] in ("rejected", "expired"):
                raise StepFailed(f"approval rejected by {a.get('by') or '?'}")
        raise StepFailed("approval: timed out")

    def sh(self, cmd: str, env: dict | None = None, check: bool = True, image: str | None = None) -> int:
        """Runs ``cmd`` (sh -c) in the step's container, output goes line by line into the log."""
        image = image or self.step_obj.image or self.run.pipeline.image or "host"
        full_env = {**self.env, **(env or {})}
        self.reporter.emit("log", step=self.step, text=f"$ {cmd}", cmd=True)
        if image == "host" or self.run.no_docker:
            argv = ["sh", "-c", cmd]
            proc_env = {**os.environ, **full_env, "CONDUIT_WORKSPACE": self.workspace}
            cwd = self.workspace
        else:
            cid = self.run.container(image, self.step_obj.memory, step=self.step)
            argv = ["docker", "exec", "-w", "/workspace", "-e", "CONDUIT_WORKSPACE=/workspace"]
            for k in full_env:
                argv += ["-e", k]   # value via docker's environment, not in argv (ps)
            # Nomad puts NOMAD_* (namespace, alloc, ...) into the container env, and docker exec inherits it: a
            # nomad CLI in the step would then target the step's own namespace. Drop those unless the step sets them.
            drop = [k for k in self.run.nomad_env.get(cid, ()) if k not in full_env]
            argv += [cid, "sh", "-c", (f"unset {' '.join(drop)}; " if drop else "") + cmd]
            proc_env, cwd = {**os.environ, **full_env}, None
        rc = self._stream(argv, proc_env, cwd)
        if rc and check:
            raise StepFailed(f"Exit-Code {rc}: {cmd}")
        return rc

    def _stream(self, argv, env=None, cwd=None) -> int:
        agent = self.run.client is not None   # own process group so a pause/abort reaches the whole command;
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env or os.environ,  # locally
                             cwd=cwd, text=True, errors="replace", bufsize=1, start_new_session=agent)  # Ctrl-C must
        self.run.procs.add(p)                                                                           # reach it
        try:
            for line in p.stdout:
                self.reporter.emit("log", step=self.step, text=line.rstrip("\n"))
            return p.wait()
        finally:
            self.run.procs.discard(p)

    # ---------- Docker helpers (run on the agent/machine, not in the step container) ----------
    def docker_build(self, tag: str, context: str = ".", dockerfile: str | None = None, build_args: dict | None = None,
                     tags: list[str] | tuple = (), env: dict | None = None) -> str:
        """Builds an image from the workspace (e.g. the Spring Boot module), to start it as a service afterwards.
        ``tags``: further tags of the same image (e.g. the branch); ``env``: for the docker CLI, e.g. the
        ``DOCKER_CONFIG`` of ``kit.ecr_login`` when the base image is in a private registry."""
        if self.run.no_docker:
            raise StepFailed("docker_build needs Docker (run without --no-docker)")
        argv = ["docker", "build", "-t", tag, "--label", "conduit.build=" + self.run.tag]   # not conduit.run: containers inherit image labels, deployed ones must not look like step containers
        for t in tags:
            argv += ["-t", t]
        if dockerfile:
            argv += ["-f", os.path.join(self.workspace, dockerfile)]
        for k, v in (build_args or {}).items():
            argv += ["--build-arg", f"{k}={v}"]
        argv.append(os.path.join(self.workspace, context))
        self.reporter.emit("log", step=self.step, text="$ " + " ".join(argv), cmd=True)
        if self._stream(argv, {**os.environ, **(env or {})}):
            raise StepFailed(f"docker build {tag} failed")
        r = subprocess.run(["docker", "image", "inspect", "-f", "{{.Id}}", tag], capture_output=True, text=True)
        self.artifact(tag, digest=r.stdout.strip() if r.returncode == 0 else None)
        return tag

    def docker_push(self, *tags: str, env: dict | None = None) -> list[str]:
        """``docker push`` of each tag on the agent; ``env`` e.g. the ``DOCKER_CONFIG`` of ``kit.ecr_login``.
        Returns the tags. Records nothing: ``docker_build`` already recorded the artifact."""
        if self.run.no_docker:
            raise StepFailed("docker_push needs Docker (run without --no-docker)")
        for t in tags:
            self.reporter.emit("log", step=self.step, text=f"$ docker push {t}", cmd=True)
            if self._stream(["docker", "push", t], {**os.environ, **(env or {})}):
                raise StepFailed(f"docker push {t} failed")
        return list(tags)

    def artifact(self, name: str, type: str = "image", digest: str | None = None):
        """Reports a build result (image, file …) for the "Deployments" page. docker_build does this itself."""
        self.reporter.emit("artifact", step=self.step, type=type, name=name, digest=digest)

    def upload(self, *patterns: str, required: bool = True) -> list[str]:
        """Keeps files of the workspace with the run (globs relative to the workspace, e.g. ``"dist/*.tar.gz"``).
        Stored under their relative path; downloadable in the run view. Locally (no server) it only lists them."""
        ws = Path(self.workspace)
        files = sorted({p for pat in patterns for p in ws.glob(pat) if p.is_file()})
        if not files and required:
            raise StepFailed(f"upload: no files match {', '.join(patterns)}")
        names = []
        for p in files:
            name = p.relative_to(ws).as_posix()
            if self.run.client and self.run.server_run:
                q = urllib.parse.urlencode({"step": self.step, "name": name})
                r = self.run.client.put_file(f"/api/runs/{self.run.server_run}/artifacts?{q}", p)
                self.log(f"⬆ {name} ({_size(r['size'])})")
            else:
                self.log(f"⬆ {name} (local run: not uploaded)")
            names.append(name)
        return names

    def test_report(self, *patterns: str, label: str = "", fail: bool = True, upload: bool = False) -> dict:
        """Reads JUnit XML reports (globs relative to the workspace), shows them in the run view and fails the step
        if a test failed (``fail=False``: only report). Surefire: ``"**/target/surefire-reports/TEST-*.xml"``,
        Apidog CLI: ``apidog run … -r junit`` then ``"apidog-reports/*.xml"``. ``upload=True`` keeps the files."""
        files = testreport.files_of(self.workspace, patterns or ("**/TEST-*.xml",))
        if not files:
            raise StepFailed(f"test_report: no files match {', '.join(patterns)}")
        r = testreport.collect(files)
        bad = r["failed"] + r["errors"]
        self.log(f"{'✗' if bad else '✓'} tests{' ' + label if label else ''}: {r['passed']} passed, {r['failed']} failed, "
                 f"{r['errors']} errors, {r['skipped']} skipped ({r['files']} file(s), {r['time']:.1f}s)")
        for c in r["cases"]:
            if c["status"] in ("failed", "error"):
                self.log(f"  ✗ {c['classname'] + '.' if c['classname'] else ''}{c['name']}: {c['message']}")
        self.reporter.emit("tests", step=self.step, label=label[:64], **r)
        if upload:
            self.upload(*patterns)
        if bad and fail:
            raise StepFailed(f"{bad} test(s) failed")
        return {k: v for k, v in r.items() if k != "cases"}

    def download(self, name: str, run: str | None = None, dest: str | None = None) -> str:
        """Fetches an artifact of this run (or of ``run``) into the workspace (at its name, or ``dest``)."""
        c = self.run.client
        rid = run or self.run.server_run
        if not c or not rid:
            raise StepFailed("ctx.download needs the server (agent or --report)")
        hit = [a for a in c.get(f"/api/runs/{rid}/artifacts") if a["name"] == name]
        if not hit:
            raise StepFailed(f"download: run {rid} has no artifact {name!r}")
        out = Path(self.workspace) / (dest or name)
        out.parent.mkdir(parents=True, exist_ok=True)
        c.get_file(f"/api/runs/{rid}/artifacts/{hit[0]['id']}", out)
        return str(out)

    def cluster(self, name: str) -> dict:
        """The Nomad cluster ``name`` as configured on the Deployments page in this run's workspace:
        ``{name, addr_secret, token_secret, workspace}`` (token_secret "" = no ACLs)."""
        c = self.run.client
        if not c:
            raise StepFailed(f"cluster {name!r}: clusters are configured on the server (run with a server)")
        q = f"?run={self.run.server_run}" if self.run.server_run else ""
        if not q:
            raise StepFailed(f"cluster {name!r}: only runs started by the server can deploy to a configured cluster")
        try:
            return c.get(f"/api/clusters/{name}/config{q}")
        except Exception as e:   # noqa: BLE001 - the server's message says what is missing
            raise StepFailed(str(e)) from None

    def deployed(self, job: str, cluster: str = "default", image: str | None = None, namespace: str = "default"):
        """Reports a deploy to a configured cluster; agents with ``--nomad`` then read its live state."""
        n = self.reporter.emit("deploy", step=self.step, cluster=cluster, job=job, image=image, namespace=namespace)
        # acknowledgement: the server knows about the deploy before it happens, so if this agent is lost
        # afterwards, another agent can verify it in Nomad instead of anybody guessing
        if not self.reporter.wait_acked(n):
            raise StepFailed("the server did not acknowledge the deploy, not deploying")

    def service(self, name: str, image: str, env: dict | None = None, port: int | None = None,
                wait_http: str | None = None, wait_log: str | None = None, timeout: int = 180,
                args: list[str] | None = None) -> str:
        """Starts a helper container (app under test, database, mock …) for the rest of the run.

        It joins the run network under the hostname ``name``; steps reach it as ``http://name:port``.
        With --no-docker, ``port`` is published on localhost. ``wait_http`` (path, e.g. "/actuator/health")
        or ``wait_log`` (text in the container log) wait until it is ready. Returns the base URL."""
        return self.run.start_service(self, name, image, env or {}, port, wait_http, wait_log, timeout, args or [])


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


class Secrets:
    """Order: environment variable CONDUIT_SECRET_<NAME>, then the server (token required)."""

    def __init__(self, client: Client | None, run_id: str | None = None):
        self.client, self.cache, self.run_id = client, {}, run_id

    def get(self, name):
        if name in self.cache:
            return self.cache[name]
        v = os.environ.get("CONDUIT_SECRET_" + name.upper())
        if v is None and self.client:
            try:   # the server resolves a workspace secret before the global one (via the run)
                v = self.client.get(f"/api/secrets/{name}" + (f"?run={self.run_id}" if self.run_id else ""))["value"]
            except RuntimeError as e:
                if "HTTP 404" not in str(e):
                    raise
        if v is None:
            raise StepFailed(f"Secret {name!r} not found: create it in Conduit under Secrets (the job's workspace or "
                             f"global); a local run takes CONDUIT_SECRET_{name.upper()}")
        self.cache[name] = v
        return v


class Run:
    def __init__(self, pipeline: Pipeline, workspace: str, client: Client | None = None, server_run: str | None = None,
                 only: list[str] | None = None, no_docker=False, quiet=False, meta: dict | None = None,
                 params: dict | None = None, attempt: int | None = None, skip: list[str] | None = None,
                 rerun_number: int | None = None, vars: dict | None = None, number: int | None = None,
                 ref: str | None = None):
        self.pipeline, self.workspace = pipeline, os.path.abspath(workspace)
        self.git = git_meta(self.workspace)
        self.number, self.branch = number, ref or self.git.get("branch")
        self.client, self.no_docker, self.only = client, no_docker, only
        self.vars, self.containers, self.services = dict(vars or {}), {}, {}
        self.container_users, self.container_jobs = {}, {}   # (image, memory) -> steps that used it; cid -> Nomad job
        self.skip, self.rerun_number = set(skip or ()), rerun_number   # re-run: steps that passed in run #rerun_number
        self.nomad_env: dict[str, list[str]] = {}   # container -> NOMAD_* variables Nomad injected
        self.procs: set = set()   # host processes of running steps (own process group, paused with SIGSTOP)
        self.server_run = server_run
        if client and not server_run:
            made = client.post("/api/runs", {"pipeline": pipeline.name, "steps": pipeline.describe(), "meta": meta or {}})
            self.server_run, self.number = made["id"], self.number or made.get("number")
        self.reporter = Reporter(client, self.server_run, quiet, attempt)
        self.reporter.on_offline, self.reporter.on_online = self.pause, self.resume
        self.secrets = Secrets(client, self.server_run)
        self.params = dict(params or {})
        self.tag = "conduit-" + uuid.uuid4().hex[:8]
        self.lock = threading.RLock()

    def network(self):
        """One Docker network per run: step containers and services find each other in it by name."""
        with self.lock:
            return self._network()

    def _network(self):
        if not getattr(self, "_net", None):
            out = subprocess.run(["docker", "network", "create", "--label", "conduit.run=" + self.tag, self.tag],
                                 capture_output=True, text=True)
            if out.returncode:
                raise StepFailed(f"docker network create: {out.stderr.strip()}")
            self._net = self.tag
        return self._net

    def container(self, image, memory=None, step=None):
        with self.lock:   # parallel steps with the same image (and memory limit) share one container
            users = self.container_users.setdefault((image, memory), {})   # ordered: the last user comes last
            users.pop(step, None)
            users[step] = True
            return self._container(image, memory, step)

    def release(self, waiting):
        """Stops the containers no step in ``waiting`` (pending or running) can still use, so a run reserves only
        what its current steps need (on Nomad, a finished Maven container would otherwise block the node until the
        run ends). Kept: a waiting step's own image, and anything a running step has used (ctx.sh(image=...)).
        A later step that runs another image via ctx.sh(image=...) just starts that container again."""
        names = {s.name for s in waiting}
        with self.lock:
            keep = {(s.image or self.pipeline.image or "host", s.memory) for s in waiting}
            for key, cid in list(self.containers.items()):
                if key in keep or self.container_users.get(key, {}).keys() & names:
                    continue
                del self.containers[key]
                users = [s for s in self.container_users.pop(key, {}) if s]
                self.reporter.emit("log", step=users[-1] if users else "docker",   # in the log of its last user
                                   text=f"stopping {key[0]}: no later step needs it")
                job = self.container_jobs.pop(cid, None)
                if job:
                    self.nomad_env.pop(cid, None)
                    nomad_steps.stop(job)
                    self.nomad_jobs.remove(job)
                else:
                    subprocess.run(["docker", "rm", "-f", cid], capture_output=True)

    def _container(self, image, memory=None, step=None):
        key = (image, memory)
        if key not in self.containers:   # logged in the step that needs it first ("starting <image>": the UI shows it in the header)
            self.reporter.emit("log", step=step or "docker", text=f"starting {image}" + (f", {memory} MB" if memory else "")
                               + (" (Nomad)" if nomad_steps.enabled() else ""))
            if nomad_steps.enabled():
                mounts = [{"type": "bind", "source": self.workspace, "target": "/workspace"}]
                mounts += [{"type": "volume", "source": f"conduit-cache-{n}", "target": p} for n, p in self.pipeline.caches.items()]
                job = self._nomad_id()
                try:
                    cid = nomad_steps.start(self, job, image, entrypoint=["sh"],
                                            args=["-c", "sleep infinity"], mounts=mounts, memory=memory)
                except RuntimeError as e:
                    raise StepFailed(str(e))
                self.containers[key], self.container_jobs[cid] = cid, job
                self.nomad_env[cid] = nomad_steps.nomad_env(cid)
                return cid
            argv = ["docker", "run", "-d", "--rm", "--label", "conduit.run=" + self.tag, "--network", self.network(),
                    "-v", f"{self.workspace}:/workspace"]
            if memory:   # swap = memory: a real limit, not one that pages to disk
                argv += ["--memory", f"{memory}m", "--memory-swap", f"{memory}m"]
            for name, path in self.pipeline.caches.items():
                argv += ["-v", f"conduit-cache-{name}:{path}"]
            argv += ["--entrypoint", "sh", image, "-c", "sleep infinity"]
            out = subprocess.run(argv, capture_output=True, text=True)
            if out.returncode:
                raise StepFailed(f"docker run {image}: {out.stderr.strip()}")
            self.containers[key] = out.stdout.strip()
        return self.containers[key]

    def start_service(self, ctx, name, image, env, port, wait_http, wait_log, timeout, args):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,40}", name):
            raise StepFailed(f"service name {name!r}: a-z, 0-9, _ and -")
        if name in self.services:
            raise StepFailed(f"service {name!r} is already running")
        host_mode = self.no_docker
        if nomad_steps.enabled() and not host_mode:
            return self._nomad_service(ctx, name, image, env, port, wait_http, wait_log, timeout, args)
        argv = ["docker", "run", "-d", "--rm", "--label", "conduit.run=" + self.tag, "--name", f"{self.tag}-{name}"]
        argv += ["-p", f"127.0.0.1:{port}:{port}"] if host_mode and port else ["--network", self.network(), "--network-alias", name]
        for k in env:
            argv += ["-e", k]
        argv += [image, *args]
        self.reporter.emit("log", step=ctx.step, text=f"⚙ Service {name} ← {image}", cmd=True)
        out = subprocess.run(argv, capture_output=True, text=True, env={**os.environ, **{k: str(v) for k, v in env.items()}})
        if out.returncode:
            raise StepFailed(f"Service {name}: {out.stderr.strip()}")
        self.services[name] = out.stdout.strip()
        return self._wait_service(ctx, name, image, port, wait_http, wait_log, timeout, host_mode)

    def _nomad_id(self) -> str:
        with self.lock:
            self._nomad_n = getattr(self, "_nomad_n", 0) + 1
            self.nomad_jobs = getattr(self, "nomad_jobs", [])
            self.nomad_jobs.append(f"ci-{self.tag[8:]}-{self._nomad_n}")
            return self.nomad_jobs[-1]

    def _nomad_service(self, ctx, name, image, env, port, wait_http, wait_log, timeout, args):
        self.reporter.emit("log", step=ctx.step, text=f"⚙ Service {name} ← {image} (Nomad)", cmd=True)
        try:
            self.services[name] = nomad_steps.start(self, self._nomad_id(), image, args=args, aliases=[name],
                                                    env=env, kind="service")
        except RuntimeError as e:
            raise StepFailed(f"Service {name}: {e}")
        return self._wait_service(ctx, name, image, port, wait_http, wait_log, timeout, False)

    def _wait_service(self, ctx, name, image, port, wait_http, wait_log, timeout, host_mode):
        cid = self.services[name]
        base = f"http://{'localhost' if host_mode else name}:{port}" if port else name
        deadline = time.time() + timeout
        while wait_http or wait_log:
            if subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", cid], capture_output=True, text=True).stdout.strip() != "true":
                raise StepFailed(f"service {name} has exited: " + self.service_logs(name, 30))
            if wait_log and wait_log in self.service_logs(name, 500):
                break
            if wait_http and self._http_ok(base + wait_http, host_mode):
                break
            if time.time() > deadline:
                raise StepFailed(f"service {name} not ready after {timeout}s; last logs:\n" + self.service_logs(name, 30))
            time.sleep(2)
        ctx.log(f"✓ service {name} ready: {base}")
        ctx.ui.badge(f"Service {name}", image.split("/")[-1], tone="ok")
        return base

    def _http_ok(self, url, host_mode):
        if host_mode:
            try:
                with urllib.request.urlopen(url, timeout=3) as r:
                    return r.status < 400
            except Exception:
                return False
        # check inside the run network: a small throwaway container (busybox wget), the host doesn't know the aliases
        return subprocess.run(["docker", "run", "--rm", "--network", self.network(), "busybox:1.36", "wget", "-q", "-O", "/dev/null",
                               "-T", "3", url], capture_output=True).returncode == 0

    def service_logs(self, name, tail=200) -> str:
        cid = self.services.get(name)
        if not cid:
            return ""
        r = subprocess.run(["docker", "logs", "--tail", str(tail), cid], capture_output=True, text=True, errors="replace")
        return r.stdout + r.stderr

    def _signal_procs(self, sig):
        for p in list(self.procs):
            if p.poll() is None:
                try:
                    os.killpg(p.pid, sig)
                except (ProcessLookupError, PermissionError):
                    pass

    def pause(self):
        """Server unreachable: freeze the run so nothing happens that nobody can see."""
        for cid in [*self.services.values(), *self.containers.values()]:
            subprocess.run(["docker", "pause", cid], capture_output=True)
        self._signal_procs(signal.SIGSTOP)

    def resume(self, aborted: bool):
        if aborted:   # execute() sees the cancel flag and cleanup() removes everything
            return
        for cid in [*self.services.values(), *self.containers.values()]:
            subprocess.run(["docker", "unpause", cid], capture_output=True)
        self._signal_procs(signal.SIGCONT)
        self.reporter.emit("log", step="conduit", text="▶ server reachable again: run resumed")

    def cleanup(self):
        shutil.rmtree(os.path.join(self.workspace, SECRET_DIR), ignore_errors=True)
        self._signal_procs(signal.SIGKILL)   # host commands of aborted steps (stopped ones die too)
        for name, cid in self.services.items():   # service logs at the end, helps with red tests
            logs = self.service_logs(name, 60).strip()
            if logs:
                for line in logs.splitlines():
                    self.reporter.emit("log", step=f"svc:{name}", text=line)
        for job_id in getattr(self, "nomad_jobs", []):
            nomad_steps.stop(job_id)
        for cid in [*self.services.values(), *self.containers.values()]:
            subprocess.run(["docker", "rm", "-f", cid], capture_output=True)
        if getattr(self, "_net", None):
            subprocess.run(["docker", "network", "rm", self._net], capture_output=True)

    def _skip_reason(self, s, state, ctx):
        if self.only and s.name not in self.only:
            return "not selected"
        bad = [d for d in s.needs if state[d] not in ("success", "allowed_failure")]
        if bad:
            return "dependency skipped" if all(state[d] == "skipped" for d in bad) else "dependency failed"
        if s.when and not s.when(ctx):
            return f"condition not met ({s.cond[3:]})" if s.cond else "condition not met"
        return None

    def _run_step(self, s, ctx) -> str:
        st = time.time()
        try:
            s.fn(ctx)
            res = "success"
        except Exception as e:
            ctx.log(f"✗ {type(e).__name__}: {e}" if not isinstance(e, StepFailed) else f"✗ {e}")
            res = "allowed_failure" if s.allow_failure or isinstance(e, StepUnstable) else "failed"
            if self.reporter.cancel.is_set():   # killed by an abort, not a real failure
                res = "cancelled"
        extra = {"vars": self._vars()} if res == "success" and self.vars else {}
        self.reporter.emit("step_end", step=s.name, status=res, duration=time.time() - st, **extra)
        return res

    def _vars(self) -> dict:
        """ctx.vars for a later re-run: JSON values only, secrets masked, at most 64 KB."""
        out = {}
        for k, v in self.vars.items():
            try:
                out[str(k)] = json.loads(self.reporter.mask(json.dumps(v)))
            except (TypeError, ValueError):
                continue
        return out if len(json.dumps(out)) <= 65536 else {}

    def _restore(self):
        """Re-run: put the files the skipped steps uploaded back into the workspace."""
        c, root = self.client, Path(self.workspace).resolve()
        for a in c.get(f"/api/runs/{self.server_run}/artifacts"):
            out = (root / a["name"]).resolve()
            if a.get("step") in self.skip and out.is_relative_to(root):
                out.parent.mkdir(parents=True, exist_ok=True)
                c.get_file(f"/api/runs/{self.server_run}/artifacts/{a['id']}", out)
                self.reporter.emit("log", step="conduit", text=f"restored {a['name']} ({a['step']})")

    def execute(self) -> bool:
        """Starts each step as soon as all its ``needs`` and ``after`` are done; up to ``parallel`` at once."""
        t0, status, state = time.time(), "success", {}
        steps = self.pipeline.order()
        if self.only:
            missing = set(self.only) - {s.name for s in steps}
            if missing:
                raise SystemExit(f"unknown steps: {', '.join(sorted(missing))}")
        self.reporter.emit("run_start", pipeline=self.pipeline.name, steps=self.pipeline.describe())
        if self.skip and self.client and self.server_run:
            self.reporter.emit("log", step="conduit", text=f"↻ re-run of #{self.rerun_number}: skipping "
                               + ", ".join(sorted(self.skip)))
            self._restore()
        pool = ThreadPoolExecutor(max_workers=self.pipeline.parallel, thread_name_prefix="step")
        pending, running = list(steps), {}
        by_name = {s.name: s for s in steps}
        try:
            while pending or running:
                progressed = True
                while progressed:   # skipped steps can unblock others
                    progressed = False
                    for s in list(pending):
                        if len(running) >= self.pipeline.parallel or self.reporter.offline.is_set():
                            break
                        if not all(d in state for d in s.needs + s.after):
                            continue
                        pending.remove(s)
                        progressed = True
                        if s.name in self.skip:
                            state[s.name] = "success"
                            self.reporter.emit("step_end", step=s.name, status="success", duration=0,
                                               reason=f"passed in #{self.rerun_number}" if self.rerun_number else "passed before")
                            continue
                        ctx = Context(self, s)
                        skip = self._skip_reason(s, state, ctx)
                        if skip:
                            state[s.name] = "skipped"
                            self.reporter.emit("step_end", step=s.name, status="skipped", reason=skip, duration=0)
                            continue
                        image = "host" if self.no_docker else (s.image or self.pipeline.image or "host")
                        self.reporter.emit("step_start", step=s.name, image=image)
                        running[pool.submit(self._run_step, s, ctx)] = s.name
                if not running and pending and self.reporter.offline.is_set() and not self.reporter.cancel.is_set():
                    time.sleep(1)   # paused before the next step could start
                    continue
                if not running and not self.reporter.cancel.is_set():
                    break   # cannot happen (order() checks for cycles), guards against an endless loop
                done, _ = wait(running, timeout=1, return_when=FIRST_COMPLETED) if running else (set(), set())
                if self.reporter.cancel.is_set():
                    status = "cancelled"
                    self.reporter.emit("log", step="conduit", text="■ aborted by request, stopping containers")
                    break
                for f in done:
                    state[running.pop(f)] = res = f.result()
                    if res == "failed":
                        status = "failed"
                if done:
                    self.release(pending + [by_name[n] for n in running.values()])
        except KeyboardInterrupt:
            status = "cancelled"
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
            self.cleanup()   # removes the containers, which ends running docker execs
            self.reporter.emit("run_end", status=status, duration=time.time() - t0)
            self.reporter.close()
        return status == "success"


def git_meta(workspace) -> dict:
    def g(*a):
        try:
            r = subprocess.run(["git", *a], cwd=workspace, capture_output=True, text=True)
        except FileNotFoundError:  # git not installed
            return None
        return r.stdout.strip() if r.returncode == 0 else None
    return {k: v for k, v in {"branch": g("rev-parse", "--abbrev-ref", "HEAD"), "commit": g("rev-parse", "--short", "HEAD"), "sha": g("rev-parse", "HEAD"),
                              "message": g("log", "-1", "--format=%s"), "host": os.uname().nodename,
                              "user": os.environ.get("USER")}.items() if v and v != "HEAD"}


def workspace_of(pipeline_file: str) -> str:
    return str(Path(pipeline_file).resolve().parent)
