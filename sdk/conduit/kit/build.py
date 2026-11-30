"""Maven, Gradle and JUnit reports."""
from __future__ import annotations

import glob
import os

from .. import testreport
from ..pipeline import StepFailed


def junit(ctx, pattern: str, label: str = "Tests") -> dict:
    """Reads JUnit XML (Surefire, Gradle, Apidog) from the workspace: the cases go to the run's Results lane (via
    ``ctx.test_report``, without failing the step) and the counts show as a widget,
    plus a pass-rate bar if tests failed."""
    tot = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "time": 0.0}
    if not testreport.files_of(ctx.workspace, [pattern]):
        ctx.ui.badge(label, f"no reports ({pattern})", tone="warn")
        return tot
    try:
        r = ctx.test_report(pattern, label=label, fail=False)
    except ValueError as e:   # not XML / not JUnit
        ctx.log(f"⚠ {e}")
        ctx.ui.badge(label, "report not readable, see log", tone="warn")
        return tot
    tot = {"tests": r["total"], "failures": r["failed"], "errors": r["errors"], "skipped": r["skipped"], "time": r["time"]}
    bad = r["failed"] + r["errors"]
    ran = r["total"] - r["skipped"]
    if r["total"]:
        ctx.ui.metric(label, f"{r['passed']}/{ran}", "green", tone="err" if bad else "ok")
        if bad:   # the count says it all when everything passed
            ctx.ui.progress(f"{label}: pass rate", r["passed"] / max(1, ran), tone="err")
    else:
        ctx.ui.badge(label, f"no test cases ({pattern})", tone="warn")
    return tot


def maven(ctx, goals: str = "verify", args: str = "", reports: bool = True, image: str | None = None) -> dict | None:
    """``./mvnw -B`` (if present, otherwise ``mvn``). With a cache: ``Pipeline(caches={"m2": "/root/.m2"})``."""
    mvn = "./mvnw" if os.path.exists(os.path.join(ctx.workspace, "mvnw")) else "mvn"
    rc = ctx.sh(f"{mvn} -B -ntp {goals} {args}".strip(), check=False, image=image)
    res = junit(ctx, "**/target/surefire-reports/TEST-*.xml", "Unit-Tests") if reports else None
    if reports and glob.glob(os.path.join(ctx.workspace, "**/target/failsafe-reports/TEST-*.xml"), recursive=True):
        junit(ctx, "**/target/failsafe-reports/TEST-*.xml", "IT-Tests")
    if rc:
        raise StepFailed(f"Maven {goals}: Exit-Code {rc}")
    return res


def gradle(ctx, tasks: str = "build", args: str = "", reports: bool = True, image: str | None = None) -> dict | None:
    """``./gradlew`` (if present, otherwise ``gradle``). Cache: ``caches={"gradle": "/root/.gradle"}``."""
    gw = "./gradlew" if os.path.exists(os.path.join(ctx.workspace, "gradlew")) else "gradle"
    rc = ctx.sh(f"{gw} --no-daemon {tasks} {args}".strip(), check=False, image=image)
    res = junit(ctx, "**/build/test-results/**/TEST-*.xml", "Tests") if reports else None
    if rc:
        raise StepFailed(f"Gradle {tasks}: Exit-Code {rc}")
    return res
