"""Fertige Bausteine für Java/Spring-Boot-Pipelines: Maven/Gradle, JUnit-Auswertung, Nomad-Deploy, Apidog-Tests, Snyk.

Alle Funktionen bekommen den ``ctx`` des Steps und rufen ``ctx.sh`` auf, laufen also im Image des Steps
(oder im angegebenen ``image``). Stand 2026-11-28: gegen echte Spring-Boot-/Nomad-/Apidog-Umgebungen
**noch nicht getestet**, nur die Mechanik (Container, Netz, JUnit-Parsing).
"""
from __future__ import annotations

import glob
import json
import os
import shlex
import xml.etree.ElementTree as ET

from .pipeline import StepFailed

MAVEN_IMAGE = "maven:3.9-eclipse-temurin-21"
GRADLE_IMAGE = "gradle:8-jdk21"
NOMAD_IMAGE = "hashicorp/nomad:1.9"
NODE_IMAGE = "node:22-alpine"
# Snyk braucht für Abhängigkeits-Scans das Build-Werkzeug des Projekts im Image (Abhängigkeitsbaum):
SNYK_IMAGE = "snyk/snyk:alpine"              # code, container, iac
SNYK_MAVEN_IMAGE = "snyk/snyk:maven-3-jdk-21"
SNYK_GRADLE_IMAGE = "snyk/snyk:gradle-8-jdk21"
SNYK_NODE_IMAGE = "snyk/snyk:node"
_SEV = ["critical", "high", "medium", "low"]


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
                 token_secret: str | None = "NOMAD_TOKEN", image: str = NOMAD_IMAGE, plan_only: bool = False,
                 cluster: str = "default", job: str | None = None, namespace: str | None = None):
    """``nomad job plan`` + ``nomad job run`` mit ``-var``. Adresse und Token kommen aus Secrets.

    ``cluster``: Name für die Seite „Deployments“ (pro Cluster eigene Secrets, z. B. ``addr_secret="NOMAD_ADDR_PROD"``).
    ``job``: Nomad-Job-ID, Standard: aus ``job "…"`` in der Datei. Das deployte Image ist ``vars["image"]``, falls gesetzt."""
    env = {"NOMAD_ADDR": ctx.secret(addr_secret)}
    if token_secret:   # None: Cluster ohne ACLs (Nomad lehnt sonst jeden Nicht-UUID-Token ab)
        env["NOMAD_TOKEN"] = ctx.secret(token_secret)
    if namespace:
        env["NOMAD_NAMESPACE"] = namespace
    var_args = " ".join(f"-var {shlex.quote(f'{k}={v}')}" for k, v in (vars or {}).items())
    job_id = job or _nomad_job_id(os.path.join(ctx.workspace, jobfile))
    job = shlex.quote(jobfile)
    # plan: Exit 0 = keine Änderung, 1 = Änderungen, 255 = Fehler
    rc = ctx.sh(f"nomad job plan {var_args} {job}", env=env, check=False, image=image)
    if rc not in (0, 1):
        raise StepFailed(f"nomad job plan: Exit-Code {rc}")
    if plan_only:
        ctx.ui.badge("Nomad", "nur Plan", tone="info")
        return
    # vor dem Run melden: `nomad job run` wartet auf das Ende des Rollouts, die Seite „Deployments“ soll ihn schon live zeigen
    ctx.deployed(job_id or os.path.basename(jobfile).split(".")[0], cluster=cluster, image=(vars or {}).get("image"),
                 namespace=namespace or "default", addr_secret=addr_secret, token_secret=token_secret or "")
    ctx.sh(f"nomad job run {var_args} {job}", env=env, image=image)
    ctx.ui.badge("Nomad", os.path.basename(jobfile) + " deployt", tone="ok")
    if env["NOMAD_ADDR"].startswith("http"):
        ctx.ui.link("Nomad-UI", env["NOMAD_ADDR"].rstrip("/") + "/ui/jobs")


def _nomad_job_id(path: str) -> str | None:
    import re
    try:
        m = re.search(r'^\s*job\s+"([^"]+)"', open(path, encoding="utf-8").read(), re.M)
    except OSError:
        return None
    return m.group(1) if m else None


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


def snyk(ctx, mode: str = "test", target: str = "", threshold: str = "high", image: str | None = None,
         token_secret: str = "SNYK_TOKEN", org: str | None = None, args: str = "", out: str = "reports/snyk",
         monitor: bool = False, check: bool = True) -> dict:
    """Snyk-Scan mit Auswertung als Widgets. Token aus Secret ``SNYK_TOKEN`` (Snyk → Account → Auth Token oder Service-Account).

    ``mode``: ``test`` (Abhängigkeiten, Image passend zum Build: SNYK_MAVEN_IMAGE/…), ``code`` (SAST),
    ``container`` (``target`` = Image, z. B. aus ``ctx.docker_build``), ``iac`` (Terraform, Kubernetes, CloudFormation; Nomad-HCL wird nicht unterstützt).
    ``threshold``: ab dieser Schwere schlägt der Step fehl (critical/high/medium/low), ``check=False`` nur berichten.
    ``monitor=True``: zusätzlich ``snyk monitor`` (Schnappschuss in der Snyk-UI, nur bei test/container).
    Exit-Codes der CLI: 0 sauber, 1 Funde, 2 Fehler, 3 kein unterstütztes Projekt."""
    if mode not in ("test", "code", "container", "iac"):
        raise StepFailed(f"snyk: unbekannter mode {mode!r}")
    if threshold not in _SEV:
        raise StepFailed(f"snyk: threshold muss einer von {_SEV} sein")
    if mode == "container" and not target:
        raise StepFailed("snyk container: target (Image) angeben")
    image = image or SNYK_IMAGE
    env = {"SNYK_TOKEN": ctx.secret(token_secret)}
    sarif = mode == "code"
    report = f"{out}/{mode}.{'sarif' if sarif else 'json'}"
    cmd = {"test": "snyk test", "code": "snyk code test", "container": "snyk container test", "iac": "snyk iac test"}[mode]
    parts = [f"mkdir -p {shlex.quote(out)} &&", cmd, shlex.quote(target) if target else "",
             f"--{'sarif' if sarif else 'json'}-file-output={shlex.quote(report)}", f"--org={shlex.quote(org)}" if org else "", args]
    rc = ctx.sh(" ".join(p for p in parts if p), env=env, check=False, image=image)
    if rc >= 2:
        raise StepFailed(f"Snyk {mode}: Exit-Code {rc} ({'kein unterstütztes Projekt' if rc == 3 else 'Fehler, siehe Log'})")
    issues = _snyk_issues(os.path.join(ctx.workspace, report), sarif)
    counts = {k: sum(1 for i in issues if i["Schwere"] == k) for k in _SEV}
    bad = sum(counts[k] for k in _SEV[:_SEV.index(threshold) + 1])
    label = f"Snyk {mode}"
    ctx.ui.metric(label, sum(counts.values()), "Funde", tone="err" if bad else ("warn" if issues else "ok"))
    ctx.ui.badge(f"{label}: Schwere", " · ".join(f"{k} {v}" for k, v in counts.items()), tone="err" if bad else "info")
    if issues:
        issues.sort(key=lambda i: _SEV.index(i["Schwere"]) if i["Schwere"] in _SEV else 9)
        ctx.ui.table(f"{label}: Funde", issues[:25])
    if monitor and mode in ("test", "container"):
        mon = f"snyk {'container ' if mode == 'container' else ''}monitor {shlex.quote(target) if target else ''}"
        ctx.sh(f"{mon} {f'--org={shlex.quote(org)}' if org else ''} {args}".strip(), env=env, check=False, image=image)
    if bad and check:
        raise StepFailed(f"Snyk {mode}: {bad} Funde ab Schwere {threshold}")
    return counts


def _snyk_issues(path: str, sarif: bool) -> list[dict]:
    """Funde aus dem JSON- (test/container/iac, auch Liste bei --all-projects) oder SARIF-Bericht (code)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    rows = []
    if sarif:
        lvl = {"error": "high", "warning": "medium", "note": "low"}
        for run in data.get("runs", []):
            for r in run.get("results", []):
                loc = (r.get("locations") or [{}])[0].get("physicalLocation", {})
                where = f"{loc.get('artifactLocation', {}).get('uri', '?')}:{loc.get('region', {}).get('startLine', '?')}"
                rows.append({"Schwere": lvl.get(r.get("level"), "low"), "Regel": r.get("ruleId", ""),
                             "Ort": where, "Text": r.get("message", {}).get("text", "")[:120]})
        return rows
    seen = set()
    for proj in data if isinstance(data, list) else [data]:
        vulns = proj.get("vulnerabilities") or proj.get("infrastructureAsCodeIssues") or []
        for v in vulns:
            key = (v.get("id"), v.get("packageName"), v.get("version"))
            if key in seen:   # dieselbe Lücke über mehrere Pfade nur einmal
                continue
            seen.add(key)
            fix = v.get("fixedIn") or []
            rows.append({"Schwere": v.get("severity", "low"), "ID": v.get("id", ""),
                         "Paket": f"{v.get('packageName', v.get('path', ''))}@{v.get('version', '')}".rstrip("@"),
                         "Titel": v.get("title", "")[:80], "Fix": ", ".join(fix[:2]) if fix else "–"})
    return rows
