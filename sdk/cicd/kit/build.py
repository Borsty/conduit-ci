"""Maven, Gradle and JUnit reports."""
from __future__ import annotations

import glob
import os
import xml.etree.ElementTree as ET

from ..pipeline import StepFailed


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
