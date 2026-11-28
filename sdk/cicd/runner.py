"""Führt eine Pipeline aus: lokal (Terminal) und/oder mit Bericht an den Server.

Container-Modell: pro Image läuft während des Runs **ein** Container (``sleep infinity``),
``ctx.sh`` macht ``docker exec`` darin. Steps mit demselben Image teilen sich also den Container
("Build komplett in einem Image"), Steps mit eigenem Image bekommen einen eigenen ("stepweise").
Der Workspace (Projektordner) ist in jedem Container unter ``/workspace`` eingehängt.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import threading
import time
import uuid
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

    def log(self, text):
        for line in str(text).splitlines() or [""]:
            self.reporter.emit("log", step=self.step, text=line)

    def secret(self, name: str) -> str:
        v = self.run.secrets.get(name)
        self.reporter.masks.append(v)
        return v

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
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=proc_env,
                             cwd=cwd, text=True, errors="replace", bufsize=1)
        for line in p.stdout:
            self.reporter.emit("log", step=self.step, text=line.rstrip("\n"))
        rc = p.wait()
        if rc and check:
            raise StepFailed(f"Exit-Code {rc}: {cmd}")
        return rc


class Secrets:
    """Reihenfolge: Umgebungsvariable CICD_SECRET_<NAME>, dann Server (Token nötig)."""

    def __init__(self, client: Client | None):
        self.client, self.cache = client, {}

    def get(self, name):
        if name in self.cache:
            return self.cache[name]
        v = os.environ.get("CICD_SECRET_" + name.upper())
        if v is None and self.client:
            v = self.client.get(f"/api/secrets/{name}")["value"]
        if v is None:
            raise StepFailed(f"Secret {name!r} nicht gefunden (weder CICD_SECRET_{name.upper()} noch Server)")
        self.cache[name] = v
        return v


class Run:
    def __init__(self, pipeline: Pipeline, workspace: str, client: Client | None = None, server_run: str | None = None,
                 only: list[str] | None = None, no_docker=False, quiet=False, meta: dict | None = None):
        self.pipeline, self.workspace = pipeline, os.path.abspath(workspace)
        self.client, self.no_docker, self.only = client, no_docker, only
        self.vars, self.containers = {}, {}
        self.server_run = server_run
        if client and not server_run:
            self.server_run = client.post("/api/runs", {"pipeline": pipeline.name, "steps": pipeline.describe(),
                                                        "meta": meta or {}})["id"]
        self.reporter = Reporter(client, self.server_run, quiet)
        self.secrets = Secrets(client)
        self.tag = "cicd-" + uuid.uuid4().hex[:8]

    def container(self, image):
        if image not in self.containers:
            self.reporter.emit("log", step="docker", text=f"starte {image}")
            out = subprocess.run(["docker", "run", "-d", "--rm", "--label", "cicd.run=" + self.tag,
                                  "-v", f"{self.workspace}:/workspace", "--entrypoint", "sh", image, "-c", "sleep infinity"],
                                 capture_output=True, text=True)
            if out.returncode:
                raise StepFailed(f"docker run {image}: {out.stderr.strip()}")
            self.containers[image] = out.stdout.strip()
        return self.containers[image]

    def cleanup(self):
        for cid in self.containers.values():
            subprocess.run(["docker", "rm", "-f", cid], capture_output=True)

    def execute(self) -> bool:
        t0, status, state = time.time(), "success", {}
        steps = self.pipeline.order()
        if self.only:
            wanted = set(self.only)
            missing = wanted - {s.name for s in steps}
            if missing:
                raise SystemExit(f"Unbekannte Steps: {', '.join(sorted(missing))}")
        self.reporter.emit("run_start", pipeline=self.pipeline.name, steps=self.pipeline.describe())
        try:
            for s in steps:
                image = s.image or self.pipeline.image or "host"
                if self.no_docker:
                    image = "host"
                skip = None
                if self.only and s.name not in self.only:
                    skip = "nicht ausgewählt"
                elif any(state.get(d) not in ("success", "allowed_failure", None) for d in s.needs):
                    skip = "Abhängigkeit fehlgeschlagen"
                ctx = Context(self, s)
                if not skip and s.when and not s.when(ctx):
                    skip = "Bedingung nicht erfüllt"
                if skip:
                    state[s.name] = "skipped"
                    self.reporter.emit("step_end", step=s.name, status="skipped", reason=skip, duration=0)
                    continue
                self.reporter.emit("step_start", step=s.name, image=image)
                st = time.time()
                try:
                    s.fn(ctx)
                    res = "success"
                except Exception as e:
                    ctx.log(f"✗ {type(e).__name__}: {e}" if not isinstance(e, StepFailed) else f"✗ {e}")
                    res = "allowed_failure" if s.allow_failure else "failed"
                state[s.name] = res
                if res == "failed":
                    status = "failed"
                self.reporter.emit("step_end", step=s.name, status=res, duration=time.time() - st)
        except KeyboardInterrupt:
            status = "cancelled"
        finally:
            self.cleanup()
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
