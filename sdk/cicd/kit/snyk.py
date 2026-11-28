"""Snyk scans (test, code, container, iac) with a severity threshold, or FAKE reports without a token."""
from __future__ import annotations

import json
import os
import shlex

from ..pipeline import StepFailed
from .fake import use_fake
from .images import SNYK_IMAGE


_SEV = ["critical", "high", "medium", "low"]


def snyk(ctx, mode: str = "test", target: str = "", threshold: str = "high", image: str | None = None,
         token_secret: str = "SNYK_TOKEN", org: str | None = None, args: str = "", out: str = "reports/snyk",
         monitor: bool = False, check: bool = True, fake: bool | str = False) -> dict:
    """Snyk-Scan mit Auswertung als Widgets. Token aus Secret ``SNYK_TOKEN`` (Snyk → Account → Auth Token oder Service-Account).

    ``mode``: ``test`` (Abhängigkeiten, Image passend zum Build: SNYK_MAVEN_IMAGE/…), ``code`` (SAST),
    ``container`` (``target`` = Image, z. B. aus ``ctx.docker_build``), ``iac`` (Terraform, Kubernetes, CloudFormation; Nomad-HCL wird nicht unterstützt).
    ``threshold``: ab dieser Schwere schlägt der Step fehl (critical/high/medium/low), ``check=False`` nur berichten.
    ``monitor=True``: zusätzlich ``snyk monitor`` (Schnappschuss in der Snyk-UI, nur bei test/container).
    Exit-Codes der CLI: 0 sauber, 1 Funde, 2 Fehler, 3 kein unterstütztes Projekt.
    ``fake=True`` (oder ``"auto"`` und kein ``SNYK_TOKEN``): kein Scan, sondern ein Beispielbericht mit erfundenen
    Funden (deutlich als FAKE markiert), damit Auswertung und Widgets ohne Snyk-Konto vorführbar sind."""
    if mode not in ("test", "code", "container", "iac"):
        raise StepFailed(f"snyk: unbekannter mode {mode!r}")
    if threshold not in _SEV:
        raise StepFailed(f"snyk: threshold muss einer von {_SEV} sein")
    if mode == "container" and not target:
        raise StepFailed("snyk container: target (Image) angeben")
    sarif = mode == "code"
    report = f"{out}/{mode}.{'sarif' if sarif else 'json'}"
    if use_fake(ctx, fake, token_secret):
        _fake_snyk_report(ctx, mode, os.path.join(ctx.workspace, report))
        return _snyk_eval(ctx, mode, report, sarif, threshold, check, " (FAKE)")
    image = image or SNYK_IMAGE
    env = {"SNYK_TOKEN": ctx.secret(token_secret)}
    cmd = {"test": "snyk test", "code": "snyk code test", "container": "snyk container test", "iac": "snyk iac test"}[mode]
    parts = [f"mkdir -p {shlex.quote(out)} &&", cmd, shlex.quote(target) if target else "",
             f"--{'sarif' if sarif else 'json'}-file-output={shlex.quote(report)}", f"--org={shlex.quote(org)}" if org else "", args]
    rc = ctx.sh(" ".join(p for p in parts if p), env=env, check=False, image=image)
    if rc >= 2:
        raise StepFailed(f"Snyk {mode}: Exit-Code {rc} ({'kein unterstütztes Projekt' if rc == 3 else 'Fehler, siehe Log'})")
    counts = _snyk_eval(ctx, mode, report, sarif, threshold, False)
    if monitor and mode in ("test", "container"):
        mon = f"snyk {'container ' if mode == 'container' else ''}monitor {shlex.quote(target) if target else ''}"
        ctx.sh(f"{mon} {f'--org={shlex.quote(org)}' if org else ''} {args}".strip(), env=env, check=False, image=image)
    bad = sum(counts[k] for k in _SEV[:_SEV.index(threshold) + 1])
    if bad and check:
        raise StepFailed(f"Snyk {mode}: {bad} Funde ab Schwere {threshold}")
    return counts


def _snyk_eval(ctx, mode, report, sarif, threshold, check, suffix="") -> dict:
    """Bericht auswerten, Widgets zeigen; ab ``threshold`` StepFailed (wenn ``check``)."""
    issues = _snyk_issues(os.path.join(ctx.workspace, report), sarif)
    counts = {k: sum(1 for i in issues if i["Schwere"] == k) for k in _SEV}
    bad = sum(counts[k] for k in _SEV[:_SEV.index(threshold) + 1])
    label = f"Snyk {mode}{suffix}"
    ctx.ui.metric(label, sum(counts.values()), "Funde", tone="err" if bad else ("warn" if issues else "ok"))
    ctx.ui.badge(f"{label}: Schwere", " · ".join(f"{k} {v}" for k, v in counts.items()), tone="err" if bad else "info")
    if issues:
        issues.sort(key=lambda i: _SEV.index(i["Schwere"]) if i["Schwere"] in _SEV else 9)
        ctx.ui.table(f"{label}: Funde", issues[:25])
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


_FAKE_VULNS = {
    "test": [("SNYK-JAVA-DEMO-1001", "medium", "org.yaml:snakeyaml", "2.2", "Denial of Service (FAKE)", ["2.3"]),
             ("SNYK-JAVA-DEMO-1002", "low", "ch.qos.logback:logback-core", "1.5.6", "Information Exposure (FAKE)", ["1.5.13"])],
    "container": [("SNYK-DEBIAN-DEMO-2001", "low", "libc6", "2.36-9", "Integer Overflow (FAKE)", [])],
    "iac": [],
}


def _fake_snyk_report(ctx, mode, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ctx.ui.badge(f"Snyk {mode}", "FAKE: kein echter Scan (kein SNYK_TOKEN)", tone="warn")
    if mode == "code":
        data = {"runs": [{"results": [{"level": "note", "ruleId": "java/DemoHardcodedValue (FAKE)",
                                       "message": {"text": "Beispiel-Fund ohne echten Scan"},
                                       "locations": [{"physicalLocation": {"artifactLocation": {"uri": "src/main/java"},
                                                                           "region": {"startLine": 1}}}]}]}]}
    else:
        data = {"vulnerabilities": [{"id": i, "severity": sev, "packageName": pkg, "version": ver, "title": t, "fixedIn": fx}
                                    for i, sev, pkg, ver, t, fx in _FAKE_VULNS[mode]]}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    ctx.log(f"FAKE Snyk {mode}: Beispielbericht {os.path.relpath(path, ctx.workspace)} geschrieben")
