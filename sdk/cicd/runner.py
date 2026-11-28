"""Führt eine Pipeline aus: lokal (Terminal) und/oder mit Bericht an den Server.

Container-Modell: pro Image läuft während des Runs **ein** Container (``sleep infinity``),
``ctx.sh`` macht ``docker exec`` darin. Steps mit demselben Image teilen sich also den Container
("Build komplett in einem Image"), Steps mit eigenem Image bekommen einen eigenen ("stepweise").
Der Workspace (Projektordner) ist in jedem Container unter ``/workspace`` eingehängt.
"""
from __future__ import annotations

import importlib.util
import os
import re
import urllib.request
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from .client import Client
from .pipeline import Pipeline, StepFailed

TONES = {"ok", "warn", "err", "info"}


def load_pipeline(path: str) -> Pipeline:
    path = os.path.abspath(path)
    spec = importlib.util.spec_from_file_location("cicd_user_pipeline", path)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, os.path.dirname(path))
    spec.loader.exec_module(mod)
    found = [v for v in vars(mod).values() if isinstance(v, Pipeline)]
    if len(found) != 1:
        raise SystemExit(f"{path}: genau eine Pipeline erwartet, gefunden: {len(found)}")
    return found[0]


class Reporter:
    """Gibt Ereignisse im Terminal aus und schickt sie gebündelt an den Server (falls verbunden)."""

    COLORS = {"ok": "32", "err": "31", "warn": "33", "info": "36", "skip": "90"}

    def __init__(self, client: Client | None, run_id: str | None, quiet=False):
        self.client, self.run_id, self.quiet = client, run_id, quiet
        self.buf, self.lock = [], threading.Lock()
        self.masks: list[str] = []
        self.color = sys.stdout.isatty()
        self._stop = threading.Event()
        if client and run_id:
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
            except OSError:  # Terminal/Pipe weg: Run läuft weiter, Bericht an den Server auch
                self.quiet = True
        if self.client and self.run_id:
            with self.lock:
                self.buf.append(ev)

    def _print(self, ev):
        k = ev["kind"]
        if k == "log":
            print(f"  {self._c('skip', ev['step'] + ' │')} {ev['text']}", flush=True)
        elif k == "step_start":
            print(self._c("info", f"▶ {ev['step']}") + self._c("skip", f"  [{ev.get('image')}]"), flush=True)
        elif k == "step_end":
            tone = {"success": "ok", "failed": "err", "skipped": "skip", "allowed_failure": "warn"}[ev["status"]]
            print(self._c(tone, f"■ {ev['step']}: {ev['status']} ({ev.get('duration', 0):.1f}s)"), flush=True)
        elif k == "ui" and ev["widget"].get("type") != "theme":
            w = ev["widget"]
            print(self._c("warn", f"  ◆ {w.get('type')}: {w.get('label', '')} {w.get('value', w.get('text', ''))}"), flush=True)
        elif k == "run_end":
            print(self._c("ok" if ev["status"] == "success" else "err", f"\nRun {ev['status']} in {ev['duration']:.1f}s"), flush=True)

    def _pump(self):
        while not self._stop.wait(1.0):
            self.flush()

    def flush(self):
        with self.lock:
            batch, self.buf = self.buf, []
        if batch:
            try:
                self.client.post(f"/api/runs/{self.run_id}/events", {"events": batch})
            except Exception as e:  # Server weg: Run läuft lokal weiter
                print(f"[cicd] Bericht an Server fehlgeschlagen: {e}", file=sys.stderr)

    def close(self):
        self._stop.set()
        if self.client and self.run_id:
            self.flush()


class UI:
    """Widgets, die die Pipeline in die Run-Ansicht der Web-UI schreibt."""

    def __init__(self, ctx):
        self.ctx = ctx

    def _w(self, **w):
        if w.get("tone", "info") not in TONES:
            raise ValueError(f"tone muss einer von {sorted(TONES)} sein")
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

    def progress(self, label, value: float, tone="info"):
        self._w(type="progress", label=str(label), value=max(0.0, min(1.0, float(value))), tone=tone)

    def theme(self, accent: str | None = None, title: str | None = None):
        """Passt die Run-Ansicht an (Akzentfarbe als CSS-Farbe, Titel)."""
        self._w(type="theme", accent=accent, title=title, tone="info")


class Context:
    def __init__(self, run, step):
        self.run, self.step_obj, self.step = run, step, step.name
        self.reporter = run.reporter
        self.ui = UI(self)
        self.workspace = run.workspace
        self.env = dict(run.pipeline.env)
        self.vars = run.vars      # freie Ablage, von Step zu Step weitergereicht
        self.local = run.server_run is None
        self.server = run.client.server if run.client else None   # URL of the server this run reports to
        self.params = dict(run.params)   # Parameter des Runs (z. B. von ctx.trigger einer Release-Pipeline)

    def log(self, text):
        for line in str(text).splitlines() or [""]:
            self.reporter.emit("log", step=self.step, text=line)

    def secret(self, name: str) -> str:
        v = self.run.secrets.get(name)
        self.reporter.masks.append(v)
        return v

    def trigger(self, *jobs: str, params: dict | None = None, wait: bool = True, timeout: float = 3600) -> dict:
        """Startet die Pipelines (Jobs) ``jobs`` auf dem Server, alle gleichzeitig, und wartet auf alle.
        Gibt {job: status} zurück; StepFailed, wenn eine nicht ``success`` endet."""
        c = self.run.client
        if not c:
            raise StepFailed("ctx.trigger braucht den Server (Agent oder --report)")
        runs = {}
        for j in jobs:
            runs[j] = c.post("/api/trigger", {"job": j, "params": params or {}, "parent": self.run.server_run})["id"]
            self.log(f"→ {j} gestartet (Run {runs[j]}){' mit ' + str(params) if params else ''}")
        self.ui.table("Ausgelöste Pipelines", [{"Pipeline": j, "Run": f"#/runs/{r}"} for j, r in runs.items()])
        if not wait:
            return runs
        res, t0 = {}, time.time()
        while len(res) < len(runs):
            if time.time() - t0 > timeout:
                raise StepFailed(f"Zeitüberschreitung beim Warten auf {', '.join(set(runs) - set(res))}")
            time.sleep(3)
            for j, r in runs.items():
                if j not in res:
                    st = c.get(f"/api/runs/{r}")["status"]
                    if st in ("success", "failed", "cancelled"):
                        res[j] = st
                        self.log(f"{'✓' if st == 'success' else '✗'} {j}: {st}")
        bad = [j for j, st in res.items() if st != "success"]
        if bad:
            raise StepFailed(f"Fehlgeschlagen: {', '.join(bad)}")
        return res

    def approve(self, message: str = "Freigabe für diesen Schritt?", timeout: float = 86400) -> str:
        """Knopfdruck: wartet, bis ein Mensch in der UI freigibt (gibt dessen Namen zurück) oder ablehnt (StepFailed).
        Lokal ohne Server: nur mit CICD_APPROVE=1."""
        c = self.run.client
        if not c or not self.run.server_run:
            if os.environ.get("CICD_APPROVE") == "1":
                self.log("Freigabe lokal per CICD_APPROVE=1")
                return "lokal"
            raise StepFailed("Freigabe nötig: lokal mit CICD_APPROVE=1 ausführen")
        self.reporter.emit("approval", step=self.step, message=message)
        self.reporter.flush()
        self.log(f"⏸ wartet auf Freigabe: {message}")
        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(3)
            try:
                a = c.get(f"/api/runs/{self.run.server_run}/approvals/{self.step}")
            except RuntimeError:
                continue   # Ereignis noch nicht verarbeitet
            if a["status"] == "approved":
                self.log(f"✓ freigegeben von {a['by']}")
                self.ui.badge("Freigabe", a["by"], tone="ok")
                return a["by"]
            if a["status"] in ("rejected", "expired"):
                raise StepFailed(f"Freigabe abgelehnt von {a.get('by') or '?'}")
        raise StepFailed("Freigabe: Zeitüberschreitung")

    def sh(self, cmd: str, env: dict | None = None, check: bool = True, image: str | None = None) -> int:
        """Führt ``cmd`` (sh -c) im Container des Steps aus, Ausgabe zeilenweise ins Log."""
        image = image or self.step_obj.image or self.run.pipeline.image or "host"
        full_env = {**self.env, **(env or {})}
        self.reporter.emit("log", step=self.step, text=f"$ {cmd}", cmd=True)
        if image == "host" or self.run.no_docker:
            argv = ["sh", "-c", cmd]
            proc_env = {**os.environ, **full_env, "CICD_WORKSPACE": self.workspace}
            cwd = self.workspace
        else:
            cid = self.run.container(image)
            argv = ["docker", "exec", "-w", "/workspace", "-e", "CICD_WORKSPACE=/workspace"]
            for k in full_env:
                argv += ["-e", k]   # Wert über die Umgebung von docker, nicht in argv (ps)
            argv += [cid, "sh", "-c", cmd]
            proc_env, cwd = {**os.environ, **full_env}, None
        rc = self._stream(argv, proc_env, cwd)
        if rc and check:
            raise StepFailed(f"Exit-Code {rc}: {cmd}")
        return rc

    def _stream(self, argv, env=None, cwd=None) -> int:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env or os.environ,
                             cwd=cwd, text=True, errors="replace", bufsize=1)
        for line in p.stdout:
            self.reporter.emit("log", step=self.step, text=line.rstrip("\n"))
        return p.wait()

    # ---------- Docker-Hilfen (laufen auf dem Agent/Rechner, nicht im Step-Container) ----------
    def docker_build(self, tag: str, context: str = ".", dockerfile: str | None = None, build_args: dict | None = None) -> str:
        """Baut ein Image aus dem Workspace (z. B. das Spring-Boot-Modul), um es danach als Service zu starten."""
        if self.run.no_docker:
            raise StepFailed("docker_build braucht Docker (ohne --no-docker ausführen)")
        argv = ["docker", "build", "-t", tag, "--label", "cicd.run=" + self.run.tag]
        if dockerfile:
            argv += ["-f", os.path.join(self.workspace, dockerfile)]
        for k, v in (build_args or {}).items():
            argv += ["--build-arg", f"{k}={v}"]
        argv.append(os.path.join(self.workspace, context))
        self.reporter.emit("log", step=self.step, text="$ " + " ".join(argv), cmd=True)
        if self._stream(argv):
            raise StepFailed(f"docker build {tag} fehlgeschlagen")
        r = subprocess.run(["docker", "image", "inspect", "-f", "{{.Id}}", tag], capture_output=True, text=True)
        self.artifact(tag, digest=r.stdout.strip() if r.returncode == 0 else None)
        return tag

    def artifact(self, name: str, type: str = "image", digest: str | None = None):
        """Meldet ein Build-Ergebnis (Image, Datei …) für die Seite „Deployments“. docker_build macht das selbst."""
        self.reporter.emit("artifact", step=self.step, type=type, name=name, digest=digest)

    def deployed(self, job: str, cluster: str = "default", image: str | None = None, namespace: str = "default",
                 addr_secret: str = "NOMAD_ADDR", token_secret: str = "NOMAD_TOKEN"):   # token_secret "": ohne ACLs
        """Meldet ein Deploy. Der Server legt den Cluster an; Agents mit ``--nomad`` lesen dann dessen Live-Zustand."""
        self.reporter.emit("deploy", step=self.step, cluster=cluster, job=job, image=image, namespace=namespace,
                           addr_secret=addr_secret, token_secret=token_secret)

    def service(self, name: str, image: str, env: dict | None = None, port: int | None = None,
                wait_http: str | None = None, wait_log: str | None = None, timeout: int = 180,
                args: list[str] | None = None) -> str:
        """Startet einen Hilfs-Container (App unter Test, Datenbank, Mock …) für den Rest des Runs.

        Er hängt im Run-Netz unter dem Hostnamen ``name``; Steps erreichen ihn als ``http://name:port``.
        Mit --no-docker wird ``port`` auf localhost veröffentlicht. ``wait_http`` (Pfad, z. B. "/actuator/health")
        bzw. ``wait_log`` (Text im Container-Log) warten, bis er bereit ist. Rückgabe: Basis-URL."""
        return self.run.start_service(self, name, image, env or {}, port, wait_http, wait_log, timeout, args or [])


class Secrets:
    """Reihenfolge: Umgebungsvariable CICD_SECRET_<NAME>, dann Server (Token nötig)."""

    def __init__(self, client: Client | None, run_id: str | None = None):
        self.client, self.cache, self.run_id = client, {}, run_id

    def get(self, name):
        if name in self.cache:
            return self.cache[name]
        v = os.environ.get("CICD_SECRET_" + name.upper())
        if v is None and self.client:
            try:   # Server löst Workspace-Secret vor globalem auf (über den Run)
                v = self.client.get(f"/api/secrets/{name}" + (f"?run={self.run_id}" if self.run_id else ""))["value"]
            except RuntimeError as e:
                if "HTTP 404" not in str(e):
                    raise
        if v is None:
            raise StepFailed(f"Secret {name!r} nicht gefunden (weder CICD_SECRET_{name.upper()} noch Server)")
        self.cache[name] = v
        return v


class Run:
    def __init__(self, pipeline: Pipeline, workspace: str, client: Client | None = None, server_run: str | None = None,
                 only: list[str] | None = None, no_docker=False, quiet=False, meta: dict | None = None,
                 params: dict | None = None):
        self.pipeline, self.workspace = pipeline, os.path.abspath(workspace)
        self.client, self.no_docker, self.only = client, no_docker, only
        self.vars, self.containers, self.services = {}, {}, {}
        self.server_run = server_run
        if client and not server_run:
            self.server_run = client.post("/api/runs", {"pipeline": pipeline.name, "steps": pipeline.describe(),
                                                        "meta": meta or {}})["id"]
        self.reporter = Reporter(client, self.server_run, quiet)
        self.secrets = Secrets(client, self.server_run)
        self.params = dict(params or {})
        self.tag = "cicd-" + uuid.uuid4().hex[:8]
        self.lock = threading.RLock()

    def network(self):
        """Ein Docker-Netz pro Run: Step-Container und Services finden sich darin über ihre Namen."""
        with self.lock:
            return self._network()

    def _network(self):
        if not getattr(self, "_net", None):
            out = subprocess.run(["docker", "network", "create", "--label", "cicd.run=" + self.tag, self.tag],
                                 capture_output=True, text=True)
            if out.returncode:
                raise StepFailed(f"docker network create: {out.stderr.strip()}")
            self._net = self.tag
        return self._net

    def container(self, image):
        with self.lock:   # parallele Steps mit gleichem Image teilen sich einen Container
            return self._container(image)

    def _container(self, image):
        if image not in self.containers:
            self.reporter.emit("log", step="docker", text=f"starte {image}")
            argv = ["docker", "run", "-d", "--rm", "--label", "cicd.run=" + self.tag, "--network", self.network(),
                    "-v", f"{self.workspace}:/workspace"]
            for name, path in self.pipeline.caches.items():
                argv += ["-v", f"cicd-cache-{name}:{path}"]
            argv += ["--entrypoint", "sh", image, "-c", "sleep infinity"]
            out = subprocess.run(argv, capture_output=True, text=True)
            if out.returncode:
                raise StepFailed(f"docker run {image}: {out.stderr.strip()}")
            self.containers[image] = out.stdout.strip()
        return self.containers[image]

    def start_service(self, ctx, name, image, env, port, wait_http, wait_log, timeout, args):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,40}", name):
            raise StepFailed(f"Service-Name {name!r}: a-z, 0-9, _ und -")
        if name in self.services:
            raise StepFailed(f"Service {name!r} läuft schon")
        host_mode = self.no_docker
        argv = ["docker", "run", "-d", "--rm", "--label", "cicd.run=" + self.tag, "--name", f"{self.tag}-{name}"]
        argv += ["-p", f"127.0.0.1:{port}:{port}"] if host_mode and port else ["--network", self.network(), "--network-alias", name]
        for k in env:
            argv += ["-e", k]
        argv += [image, *args]
        self.reporter.emit("log", step=ctx.step, text=f"⚙ Service {name} ← {image}", cmd=True)
        out = subprocess.run(argv, capture_output=True, text=True, env={**os.environ, **{k: str(v) for k, v in env.items()}})
        if out.returncode:
            raise StepFailed(f"Service {name}: {out.stderr.strip()}")
        cid = out.stdout.strip()
        self.services[name] = cid
        base = f"http://{'localhost' if host_mode else name}:{port}" if port else name
        deadline = time.time() + timeout
        while wait_http or wait_log:
            if subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", cid], capture_output=True, text=True).stdout.strip() != "true":
                raise StepFailed(f"Service {name} ist beendet: " + self.service_logs(name, 30))
            if wait_log and wait_log in self.service_logs(name, 500):
                break
            if wait_http and self._http_ok(base + wait_http, host_mode):
                break
            if time.time() > deadline:
                raise StepFailed(f"Service {name} nach {timeout}s nicht bereit; letzte Logs:\n" + self.service_logs(name, 30))
            time.sleep(2)
        ctx.log(f"✓ Service {name} bereit: {base}")
        ctx.ui.badge(f"Service {name}", image.split("/")[-1], tone="ok")
        return base

    def _http_ok(self, url, host_mode):
        if host_mode:
            try:
                with urllib.request.urlopen(url, timeout=3) as r:
                    return r.status < 400
            except Exception:
                return False
        # im Run-Netz prüfen: kleiner Wegwerf-Container (busybox wget), Host kennt die Aliasse nicht
        return subprocess.run(["docker", "run", "--rm", "--network", self.network(), "busybox:1.36", "wget", "-q", "-O", "/dev/null",
                               "-T", "3", url], capture_output=True).returncode == 0

    def service_logs(self, name, tail=200) -> str:
        cid = self.services.get(name)
        if not cid:
            return ""
        r = subprocess.run(["docker", "logs", "--tail", str(tail), cid], capture_output=True, text=True, errors="replace")
        return r.stdout + r.stderr

    def cleanup(self):
        for name, cid in self.services.items():   # Logs der Services ans Ende, hilft bei roten Tests
            logs = self.service_logs(name, 60).strip()
            if logs:
                for line in logs.splitlines():
                    self.reporter.emit("log", step=f"svc:{name}", text=line)
        for cid in [*self.services.values(), *self.containers.values()]:
            subprocess.run(["docker", "rm", "-f", cid], capture_output=True)
        if getattr(self, "_net", None):
            subprocess.run(["docker", "network", "rm", self._net], capture_output=True)

    def _skip_reason(self, s, state, ctx):
        if self.only and s.name not in self.only:
            return "nicht ausgewählt"
        if any(state[d] not in ("success", "allowed_failure") for d in s.needs):
            return "Abhängigkeit fehlgeschlagen"
        if s.when and not s.when(ctx):
            return "Bedingung nicht erfüllt"
        return None

    def _run_step(self, s, ctx) -> str:
        st = time.time()
        try:
            s.fn(ctx)
            res = "success"
        except Exception as e:
            ctx.log(f"✗ {type(e).__name__}: {e}" if not isinstance(e, StepFailed) else f"✗ {e}")
            res = "allowed_failure" if s.allow_failure else "failed"
        self.reporter.emit("step_end", step=s.name, status=res, duration=time.time() - st)
        return res

    def execute(self) -> bool:
        """Startet jeden Step, sobald alle ``needs`` und ``after`` fertig sind; bis zu ``parallel`` gleichzeitig."""
        t0, status, state = time.time(), "success", {}
        steps = self.pipeline.order()
        if self.only:
            missing = set(self.only) - {s.name for s in steps}
            if missing:
                raise SystemExit(f"Unbekannte Steps: {', '.join(sorted(missing))}")
        self.reporter.emit("run_start", pipeline=self.pipeline.name, steps=self.pipeline.describe())
        pool = ThreadPoolExecutor(max_workers=self.pipeline.parallel, thread_name_prefix="step")
        pending, running = list(steps), {}
        try:
            while pending or running:
                progressed = True
                while progressed:   # Übersprungene Steps können weitere freigeben
                    progressed = False
                    for s in list(pending):
                        if len(running) >= self.pipeline.parallel:
                            break
                        if not all(d in state for d in s.needs + s.after):
                            continue
                        pending.remove(s)
                        progressed = True
                        ctx = Context(self, s)
                        skip = self._skip_reason(s, state, ctx)
                        if skip:
                            state[s.name] = "skipped"
                            self.reporter.emit("step_end", step=s.name, status="skipped", reason=skip, duration=0)
                            continue
                        image = "host" if self.no_docker else (s.image or self.pipeline.image or "host")
                        self.reporter.emit("step_start", step=s.name, image=image)
                        running[pool.submit(self._run_step, s, ctx)] = s.name
                if not running:
                    break   # kann nicht passieren (order() prüft Zyklen), schützt vor Endlosschleife
                done, _ = wait(running, return_when=FIRST_COMPLETED)
                for f in done:
                    state[running.pop(f)] = res = f.result()
                    if res == "failed":
                        status = "failed"
        except KeyboardInterrupt:
            status = "cancelled"
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
            self.cleanup()   # entfernt die Container, laufende docker exec enden dadurch
            self.reporter.emit("run_end", status=status, duration=time.time() - t0)
            self.reporter.close()
        return status == "success"


def git_meta(workspace) -> dict:
    def g(*a):
        try:
            r = subprocess.run(["git", *a], cwd=workspace, capture_output=True, text=True)
        except FileNotFoundError:  # kein git installiert
            return None
        return r.stdout.strip() if r.returncode == 0 else None
    return {k: v for k, v in {"branch": g("rev-parse", "--abbrev-ref", "HEAD"), "commit": g("rev-parse", "--short", "HEAD"),
                              "message": g("log", "-1", "--format=%s"), "host": os.uname().nodename,
                              "user": os.environ.get("USER")}.items() if v}


def workspace_of(pipeline_file: str) -> str:
    return str(Path(pipeline_file).resolve().parent)
