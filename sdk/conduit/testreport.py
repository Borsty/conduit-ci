"""JUnit XML test reports: JUnit/Gradle, Maven Surefire and Failsafe (``TEST-*.xml``), Apidog CLI (``-r junit``),
pytest (``--junitxml``), jest-junit and anything else writing the common ``<testsuite>/<testcase>`` format."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

MAX_CASES = 2000         # cases sent to the server per report: failed/error first, then skipped, then passed
MAX_MESSAGE, MAX_OUTPUT = 500, 2000


def _f(v) -> float:
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return 0.0


def _cases(root):
    if root.tag == "testcase":
        yield root
    for el in root.iter("testcase"):
        if el is not root:
            yield el


def parse(path) -> dict:
    """{total, passed, failed, errors, skipped, time, cases} of one file (passed cases without message/output).
    Raises ValueError."""
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as e:
        raise ValueError(f"{path}: not XML ({e})") from None
    if root.tag not in ("testsuites", "testsuite", "testcase"):
        raise ValueError(f"{path}: not a JUnit report (root <{root.tag}>)")
    out = {"total": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0, "time": 0.0, "cases": []}
    for tc in _cases(root):
        out["total"] += 1
        out["time"] += _f(tc.get("time"))
        bad = next((tc.find(t) for t in ("failure", "error", "skipped") if tc.find(t) is not None), None)
        if bad is None:
            # Surefire reruns: <flakyFailure> next to a pass means it passed in the end
            out["passed"] += 1
            if len(out["cases"]) < MAX_CASES:
                out["cases"].append({"name": tc.get("name", "?")[:300], "classname": (tc.get("classname") or "")[:300],
                                     "status": "passed", "time": _f(tc.get("time")), "message": "", "output": ""})
            continue
        status = {"failure": "failed", "error": "errors", "skipped": "skipped"}[bad.tag]
        out[status] += 1
        if len(out["cases"]) < MAX_CASES or status != "skipped":   # failures always (collect() caps)
            text = (bad.text or "").strip()
            sysout = "\n".join(x.text.strip() for x in tc.findall("system-out") + tc.findall("system-err") if x.text)
            out["cases"].append({
                "name": tc.get("name", "?")[:300], "classname": (tc.get("classname") or "")[:300],
                "status": {"failed": "failed", "errors": "error", "skipped": "skipped"}[status],
                "time": _f(tc.get("time")), "message": (bad.get("message") or text.split("\n", 1)[0])[:MAX_MESSAGE],
                "output": (text + ("\n" + sysout if sysout else ""))[:MAX_OUTPUT] if status != "skipped" else ""})
    return out


def collect(files) -> dict:
    """Sums several files; failed/error cases first in the case list, passed last."""
    total = {"total": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0, "time": 0.0, "cases": [], "files": 0}
    for f in files:
        r = parse(f)
        total["files"] += 1
        for k in ("total", "passed", "failed", "errors", "skipped", "time"):
            total[k] += r[k]
        total["cases"] += r["cases"]
    rank = {"failed": 0, "error": 0, "skipped": 1, "passed": 2}
    total["cases"] = sorted(total["cases"], key=lambda c: rank.get(c["status"], 0))[:MAX_CASES]
    total["time"] = round(total["time"], 3)
    return total


def files_of(workspace, patterns) -> list[Path]:
    ws = Path(workspace)
    return sorted({p for pat in patterns for p in ws.glob(pat) if p.is_file()})
