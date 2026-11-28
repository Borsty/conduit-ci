"""Fertige Bausteine für Java/Spring-Boot-Pipelines: Maven/Gradle, JUnit-Auswertung, Nomad-Deploy, Apidog-Tests.

Alle Funktionen bekommen den ``ctx`` des Steps und rufen ``ctx.sh`` auf, laufen also im Image des Steps
(oder im angegebenen ``image``). Stand 2026-11-28: gegen echte Spring-Boot-/Nomad-/Apidog-Umgebungen
**noch nicht getestet**, nur die Mechanik (Container, Netz, JUnit-Parsing).
"""
from __future__ import annotations

import glob
import os
import shlex
import xml.etree.ElementTree as ET

from .pipeline import StepFailed

MAVEN_IMAGE = "maven:3.9-eclipse-temurin-21"
GRADLE_IMAGE = "gradle:8-jdk21"
NOMAD_IMAGE = "hashicorp/nomad:1.9"
NODE_IMAGE = "node:22-alpine"


def junit(ctx, pattern: str, label: str = "Tests") -> dict:
    """Liest JUnit-XML (Surefire, Gradle, Apidog) aus dem Workspace und zeigt Ergebnis-Widgets."""
    tot = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "time": 0.0}
    failed = []
    for path in sorted(glob.glob(os.path.join(ctx.workspace, pattern), recursive=True)):
        try:
            root = ET.parse(path).getroot()
        except ET.ParseError as e:
            ctx.log(f"⚠ {os.path.relpath(path, ctx.workspace)}: {e}")
            continue
        suites = [root] if root.tag == "testsuite" else root.iter("testsuite")
        for s in suites:
            for k in ("tests", "failures", "errors", "skipped"):
                tot[k] += int(float(s.get(k, 0) or 0))
            tot["time"] += float(s.get("time", 0) or 0)
            for tc in s.iter("testcase"):
                if tc.find("failure") is not None or tc.find("error") is not None:
                    failed.append({"Test": f"{tc.get('classname', '')}.{tc.get('name', '')}".strip("."),
                                   "Zeit": f"{float(tc.get('time', 0) or 0):.2f}s"})
    bad = tot["failures"] + tot["errors"]
    ok = tot["tests"] - bad - tot["skipped"]
    if tot["tests"]:
        ctx.ui.metric(label, f"{ok}/{tot['tests'] - tot['skipped']}", "grün", tone="err" if bad else "ok")
        ctx.ui.progress(f"{label}: Erfolgsquote", ok / max(1, tot["tests"] - tot["skipped"]), tone="err" if bad else "ok")
        if failed:
            ctx.ui.table(f"{label}: fehlgeschlagen", failed[:25])
    else:
        ctx.ui.badge(label, f"keine Berichte ({pattern})", tone="warn")
    return tot


def maven(ctx, goals: str = "verify", args: str = "", reports: bool = True, image: str | None = None) -> dict | None:
    """``./mvnw -B`` (falls vorhanden, sonst ``mvn``). Mit Cache: ``Pipeline(caches={"m2": "/root/.m2"})``."""
    mvn = "./mvnw" if os.path.exists(os.path.join(ctx.workspace, "mvnw")) else "mvn"
    rc = ctx.sh(f"{mvn} -B -ntp {goals} {args}".strip(), check=False, image=image)
    res = junit(ctx, "**/target/surefire-reports/TEST-*.xml", "Unit-Tests") if reports else None
    if reports and glob.glob(os.path.join(ctx.workspace, "**/target/failsafe-reports/TEST-*.xml"), recursive=True):
        junit(ctx, "**/target/failsafe-reports/TEST-*.xml", "IT-Tests")
    if rc:
        raise StepFailed(f"Maven {goals}: Exit-Code {rc}")
    return res


def gradle(ctx, tasks: str = "build", args: str = "", reports: bool = True, image: str | None = None) -> dict | None:
    """``./gradlew`` (falls vorhanden, sonst ``gradle``). Cache: ``caches={"gradle": "/root/.gradle"}``."""
    gw = "./gradlew" if os.path.exists(os.path.join(ctx.workspace, "gradlew")) else "gradle"
    rc = ctx.sh(f"{gw} --no-daemon {tasks} {args}".strip(), check=False, image=image)
    res = junit(ctx, "**/build/test-results/**/TEST-*.xml", "Tests") if reports else None
    if rc:
        raise StepFailed(f"Gradle {tasks}: Exit-Code {rc}")
    return res


def nomad_deploy(ctx, jobfile: str, vars: dict | None = None, addr_secret: str = "NOMAD_ADDR",
                 token_secret: str = "NOMAD_TOKEN", image: str = NOMAD_IMAGE, plan_only: bool = False):
    """``nomad job plan`` + ``nomad job run`` mit ``-var``. Adresse und Token kommen aus Secrets."""
    env = {"NOMAD_ADDR": ctx.secret(addr_secret), "NOMAD_TOKEN": ctx.secret(token_secret)}
    var_args = " ".join(f"-var {shlex.quote(f'{k}={v}')}" for k, v in (vars or {}).items())
    job = shlex.quote(jobfile)
    # plan: Exit 0 = keine Änderung, 1 = Änderungen, 255 = Fehler
    rc = ctx.sh(f"nomad job plan {var_args} {job}", env=env, check=False, image=image)
    if rc not in (0, 1):
        raise StepFailed(f"nomad job plan: Exit-Code {rc}")
    if plan_only:
        ctx.ui.badge("Nomad", "nur Plan", tone="info")
        return
    ctx.sh(f"nomad job run {var_args} {job}", env=env, image=image)
    ctx.ui.badge("Nomad", os.path.basename(jobfile) + " deployt", tone="ok")
    if env["NOMAD_ADDR"].startswith("http"):
        ctx.ui.link("Nomad-UI", env["NOMAD_ADDR"].rstrip("/") + "/ui/jobs")


def apidog(ctx, scenario: str | None = None, folder: str | None = None, environment: str | None = None,
           env_vars: dict | None = None, token_secret: str = "APIDOG_ACCESS_TOKEN", out: str = "reports/apidog",
           image: str = NODE_IMAGE, extra: str = "", check: bool = True) -> dict:
    """Apidog-CLI (``npx apidog-cli run``) gegen einen Service; ``env_vars`` z. B. {"baseUrl": "http://app:8080"}.

    ``scenario`` = Testszenario-ID (-t), ``folder`` = Ordner-ID (-f), ``environment`` = Umgebungs-ID (-e).
    Ergebnis: JUnit-Bericht in ``out``, ausgewertet als Widgets."""
    if not (scenario or folder):
        raise StepFailed("apidog: scenario oder folder angeben")
    parts = ["npx -y apidog-cli@latest run --access-token \"$APIDOG_ACCESS_TOKEN\""]
    parts.append(f"-t {shlex.quote(scenario)}" if scenario else f"-f {shlex.quote(folder)}")
    if environment:
        parts.append(f"-e {shlex.quote(environment)}")
    for k, v in (env_vars or {}).items():
        parts.append(f"--env-var {shlex.quote(f'{k}={v}')}")
    parts += ["-r cli,junit", f"--out-dir {shlex.quote(out)}", extra]
    rc = ctx.sh(" ".join(p for p in parts if p), env={"APIDOG_ACCESS_TOKEN": ctx.secret(token_secret)},
                check=False, image=image)
    res = junit(ctx, f"{out}/**/*.xml", "Apidog")
    if rc and check:
        raise StepFailed(f"Apidog: Exit-Code {rc}")
    return res
