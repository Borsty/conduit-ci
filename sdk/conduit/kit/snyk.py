"""Snyk scans (test, code, container, iac) with a severity threshold, or FAKE reports without a token."""
from __future__ import annotations

import json
import os
import shlex

from ..pipeline import StepFailed, StepUnstable
from .fake import use_fake
from .images import SNYK_IMAGE


_SEV = ["critical", "high", "medium", "low"]


def snyk(ctx, mode: str = "test", target: str = "", threshold: str = "high", image: str | None = None,
         token_secret: str = "SNYK_TOKEN", org: str | None = None, args: str = "", out: str = "reports/snyk",
         monitor: bool = False, check: bool = True, fake: bool | str = False, report_only: bool = False,
         debug: bool = False) -> dict:
    """Snyk scan with the results shown as widgets. Token from the secret ``SNYK_TOKEN`` (Snyk → Account → Auth Token or a service account).

    ``mode``: ``test`` (dependencies, image matching the build: SNYK_MAVEN_IMAGE/…), ``code`` (SAST),
    ``image``: default the step's image if it is a Snyk image (``snyk/snyk:maven-…`` etc.), else ``snyk/snyk:alpine``,
    which has no build tool: ``snyk test`` on a Maven project there fails with ``spawn mvn ENOENT`` / exit code -2.
    ``container`` (``target`` = image, e.g. from ``ctx.docker_build``), ``iac`` (Terraform, Kubernetes, CloudFormation; Nomad HCL is not supported).
    ``threshold``: the step fails from this severity up (critical/high/medium/low), ``check=False`` only reports.
    ``monitor=True``: also runs ``snyk monitor`` (snapshot in the Snyk UI, test/container only).
    ``report_only=True``: the step never fails because of Snyk, neither findings nor a CLI error (missing token, no
    supported project, network). Findings only show as widgets (step green); a scan that could not run marks the step
    ``allowed_failure`` (yellow, StepUnstable), the run goes on. Jenkins' ``failOnIssues: false, failOnError: false``.
    CLI exit codes: 0 clean, 1 findings, 2 error, 3 no supported project.
    ``debug=True``: ``snyk -d`` (test and monitor), the CLI's debug output incl. STDERR/STDOUT of the build tool it
    runs (e.g. ``Child process failed with exit code: -2``); goes before ``args``, so it works with ``args="-- …"``.
    ``fake=True`` (or ``"auto"`` and no ``SNYK_TOKEN``): no scan, but a sample report with made-up
    findings (clearly marked FAKE), so the evaluation and widgets can be demonstrated without a Snyk account."""
    if mode not in ("test", "code", "container", "iac"):
        raise StepFailed(f"snyk: unknown mode {mode!r}")
    if threshold not in _SEV:
        raise StepFailed(f"snyk: threshold must be one of {_SEV}")
    if mode == "container" and not target:
        raise StepFailed("snyk container: pass a target (image)")
    sarif = mode == "code"
    report = f"{out}/{mode}.{'sarif' if sarif else 'json'}"
    if use_fake(ctx, fake, token_secret):
        _fake_snyk_report(ctx, mode, os.path.join(ctx.workspace, report))
        return _snyk_eval(ctx, mode, report, sarif, threshold, check, " (FAKE)")
    # The step's own image if it is a Snyk one (e.g. @p.step(image=SNYK_MAVEN_IMAGE): mvn for snyk test), else alpine
    step_image = ctx.step_obj.image or ""
    image = image or (step_image if "snyk" in step_image else SNYK_IMAGE)
    if report_only:
        check = False
        try:
            env = {"SNYK_TOKEN": ctx.secret(token_secret)}
        except StepFailed as e:
            ctx.ui.badge(f"Snyk {mode}", "not run: no token", tone="warn")
            raise StepUnstable(f"Snyk {mode} not run: {e}") from None
    else:
        env = {"SNYK_TOKEN": ctx.secret(token_secret)}
    cmd = {"test": "snyk test", "code": "snyk code test", "container": "snyk container test", "iac": "snyk iac test"}[mode]
    dbg = "-d" if debug else ""
    parts = [f"mkdir -p {shlex.quote(out)} &&", cmd, dbg, shlex.quote(target) if target else "",
             f"--{'sarif' if sarif else 'json'}-file-output={shlex.quote(report)}", f"--org={shlex.quote(org)}" if org else "", args]
    rc = ctx.sh(" ".join(p for p in parts if p), env=env, check=False, image=image)
    if rc >= 2 and report_only:
        why = "no supported project" if rc == 3 else "error, see log"
        ctx.ui.badge(f"Snyk {mode}", f"not run: exit code {rc}, {why}", tone="warn")
        raise StepUnstable(f"Snyk {mode} not run: exit code {rc} ({why})")
    if rc >= 2:
        raise StepFailed(f"Snyk {mode}: Exit-Code {rc} ({'no supported project' if rc == 3 else 'error, see log'})")
    counts = _snyk_eval(ctx, mode, report, sarif, threshold, False)
    if monitor and mode in ("test", "container"):
        mon = f"snyk {'container ' if mode == 'container' else ''}monitor {shlex.quote(target) if target else ''}"
        ctx.sh(" ".join(p for p in (mon.strip(), dbg, f"--org={shlex.quote(org)}" if org else "", args) if p), env=env, check=False,
               image=image)
    bad = sum(counts[k] for k in _SEV[:_SEV.index(threshold) + 1])
    if bad and check:
        raise StepFailed(f"Snyk {mode}: {bad} findings of severity {threshold} or higher")
    return counts


def _snyk_eval(ctx, mode, report, sarif, threshold, check, suffix="") -> dict:
    """Evaluate the report and show widgets; StepFailed from ``threshold`` up (if ``check``)."""
    issues = _snyk_issues(os.path.join(ctx.workspace, report), sarif)
    counts = {k: sum(1 for i in issues if i["Severity"] == k) for k in _SEV}
    bad = sum(counts[k] for k in _SEV[:_SEV.index(threshold) + 1])
    label = f"Snyk {mode}{suffix}"
    ctx.ui.metric(label, sum(counts.values()), "findings", tone="err" if bad else ("warn" if issues else "ok"))
    ctx.ui.badge(f"{label}: severity", " · ".join(f"{k} {v}" for k, v in counts.items()), tone="err" if bad else "info")
    if issues:
        issues.sort(key=lambda i: _SEV.index(i["Severity"]) if i["Severity"] in _SEV else 9)
        ctx.ui.table(f"{label}: findings", issues[:25])
    if bad and check:
        raise StepFailed(f"Snyk {mode}: {bad} findings of severity {threshold} or higher")
    return counts


def _snyk_issues(path: str, sarif: bool) -> list[dict]:
    """Findings from the JSON report (test/container/iac, also a list with --all-projects) or the SARIF report (code)."""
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
                rows.append({"Severity": lvl.get(r.get("level"), "low"), "Rule": r.get("ruleId", ""),
                             "Location": where, "Text": r.get("message", {}).get("text", "")[:120]})
        return rows
    seen = set()
    for proj in data if isinstance(data, list) else [data]:
        vulns = proj.get("vulnerabilities") or proj.get("infrastructureAsCodeIssues") or []
        for v in vulns:
            key = (v.get("id"), v.get("packageName"), v.get("version"))
            if key in seen:   # the same vulnerability via several paths only once
                continue
            seen.add(key)
            fix = v.get("fixedIn") or []
            rows.append({"Severity": v.get("severity", "low"), "ID": v.get("id", ""),
                         "Package": f"{v.get('packageName', v.get('path', ''))}@{v.get('version', '')}".rstrip("@"),
                         "Title": v.get("title", "")[:80], "Fix": ", ".join(fix[:2]) if fix else "–"})
    return rows


_FAKE_VULNS = {
    "test": [("SNYK-JAVA-DEMO-1001", "medium", "org.yaml:snakeyaml", "2.2", "Denial of Service (FAKE)", ["2.3"]),
             ("SNYK-JAVA-DEMO-1002", "low", "ch.qos.logback:logback-core", "1.5.6", "Information Exposure (FAKE)", ["1.5.13"])],
    "container": [("SNYK-DEBIAN-DEMO-2001", "low", "libc6", "2.36-9", "Integer Overflow (FAKE)", [])],
    "iac": [],
}


def _fake_snyk_report(ctx, mode, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ctx.ui.badge(f"Snyk {mode}", "FAKE: no real scan (no SNYK_TOKEN)", tone="warn")
    if mode == "code":
        data = {"runs": [{"results": [{"level": "note", "ruleId": "java/DemoHardcodedValue (FAKE)",
                                       "message": {"text": "sample finding without a real scan"},
                                       "locations": [{"physicalLocation": {"artifactLocation": {"uri": "src/main/java"},
                                                                           "region": {"startLine": 1}}}]}]}]}
    else:
        data = {"vulnerabilities": [{"id": i, "severity": sev, "packageName": pkg, "version": ver, "title": t, "fixedIn": fx}
                                    for i, sev, pkg, ver, t, fx in _FAKE_VULNS[mode]]}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    ctx.log(f"FAKE Snyk {mode}: sample report {os.path.relpath(path, ctx.workspace)} written")
