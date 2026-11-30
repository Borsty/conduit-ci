"""Build parameters of a job: typed fields with defaults that can be small scripts (placeholders).

A definition: ``{"name", "type": text|textarea|choice|number|bool, "label", "default", "choices", "min", "max",
"required", "help"}``. Defaults (and choices) may contain placeholders, filled when a run is created:

  {next}          number the new run gets          {last}        number of the previous run (0 if none)
  {date}          2026-11-29 (UTC)                 {datetime}    20261129-1731 (UTC)
  {year} / {yy}   2026 / 26 (UTC)                  {week}        ISO week, two digits: 01 … 53 (UTC)
  {branch}        branch the run builds ({ref})    {prev:NAME}   value of parameter NAME in the previous run
  {branch~REGEX}  "true" if the whole branch name matches REGEX, else "false" (REGEX without braces)
  {inc:NAME}      that value with its last number + 1 (R-41 → R-42; no number: value + "1"; none yet: "")
  {inc:NAME|R-1}  ... with a fallback if there is no previous value

``{{`` and ``}}`` are literal braces. Example "revision" default: ``1.4.{next}``, ``{inc:revision|R-1}`` or ``1.{yy}{week}.{next}`` (1.2649.17).
A ``bool`` parameter is "true" or "false" (given 1/0, yes/no, on/off are accepted), e.g. default
``{branch~main|release/.*}`` for "publish" only on main and release branches.
Values given when triggering win over defaults; parameters without a definition pass through unchanged.
"""
from __future__ import annotations

import json
import re
import time

NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
TYPES = ("text", "textarea", "choice", "number", "bool")
PH = re.compile(r"\{\{|\}\}|\{branch~([^{}]*)\}|\{([a-z]+)(?::([A-Za-z_][A-Za-z0-9_]*))?(?:\|([^{}]*))?\}")


BOOL = {**dict.fromkeys(("true", "1", "yes", "on"), "true"), **dict.fromkeys(("false", "0", "no", "off", ""), "false")}


def effective(job_defs, pipe_defs) -> list[dict]:
    """Definitions of a job: the ones declared in the pipeline file, then the job's own (same name: the job's wins)."""
    job = json.loads(job_defs or "[]") if isinstance(job_defs, (str, type(None))) else job_defs
    pipe = json.loads(pipe_defs or "[]") if isinstance(pipe_defs, (str, type(None))) else pipe_defs
    own = {d["name"]: d for d in job}
    return [own.pop(d["name"], d | {"from": "pipeline"}) for d in pipe] + list(own.values())

def clean_defs(v) -> list[dict]:
    if isinstance(v, str):
        v = json.loads(v or "[]")
    out, seen = [], set()
    for d in (v or [])[:30]:
        name = str(d.get("name", "")).strip()
        if not NAME.match(name) or name in seen:
            raise ValueError(f"parameter name {name!r}: letters, digits, _ (not starting with a digit), unique")
        seen.add(name)
        t = d.get("type") or "text"
        if t not in TYPES:
            raise ValueError(f"parameter {name}: type must be one of {', '.join(TYPES)}")
        p = {"name": name, "type": t, "label": str(d.get("label") or "")[:100], "default": str(d.get("default") or "")[:500],
             "required": bool(d.get("required")), "help": str(d.get("help") or "")[:200]}
        if t == "choice":
            ch = d.get("choices") or []
            ch = [c.strip() for c in (ch.split(",") if isinstance(ch, str) else ch)]
            p["choices"] = [str(c)[:200] for c in ch if str(c)][:50]
            if not p["choices"]:
                raise ValueError(f"parameter {name}: a dropdown needs choices")
        if t == "number":
            for k in ("min", "max"):
                if d.get(k) not in (None, ""):
                    p[k] = float(d[k])
        render(p["default"], {"next": 1, "last": 0, "ref": "main", "prev": {}})   # placeholder errors at save time
        out.append(p)
    return out


def _inc(v: str) -> str:
    m = re.search(r"(\d+)(\D*)$", v)
    return v[:m.start(1)] + str(int(m.group(1)) + 1).zfill(len(m.group(1))) + m.group(2) if m else v + "1"


def render(tpl: str, ctx: dict) -> str:
    def one(m):
        if m.group(0) in ("{{", "}}"):
            return m.group(0)[0]
        rx, key, arg, fb = m.groups()
        if rx is not None:
            try:
                return "true" if re.fullmatch(rx, ctx["ref"]) else "false"
            except re.error as e:
                raise ValueError(f"bad regex in {m.group(0)}: {e}") from None
        if key in ("next", "last", "ref", "branch"):
            return str(ctx["ref" if key == "branch" else key])
        if key == "date":
            return time.strftime("%Y-%m-%d", time.gmtime())
        if key == "datetime":
            return time.strftime("%Y%m%d-%H%M", time.gmtime())
        if key in ("year", "yy", "week"):
            return time.strftime({"year": "%Y", "yy": "%y", "week": "%V"}[key], time.gmtime())
        if key in ("prev", "inc") and arg:
            prev = ctx["prev"].get(arg)
            if prev in (None, ""):
                return fb or ""
            return prev if key == "prev" else _inc(prev)
        raise ValueError(f"unknown placeholder {m.group(0)} (next, last, date, datetime, year, yy, week, branch, branch~REGEX, prev:NAME, inc:NAME)")
    rest = PH.sub("", tpl)
    if "{" in rest or "}" in rest:
        raise ValueError(f"unbalanced brace in {tpl!r} (use {{{{ and }}}} for literal braces)")
    return PH.sub(one, tpl)


def context(c, pipeline: str, ref: str, number: int) -> dict:
    """Placeholder values; ``c`` is a DB connection (inside the transaction that creates the run)."""
    prev = {}
    for (meta,) in c.execute("SELECT meta FROM runs WHERE pipeline=? ORDER BY number DESC LIMIT 50", (pipeline,)):
        for k, v in (json.loads(meta or "{}").get("params") or {}).items():
            prev.setdefault(k, v)   # newest run that had the parameter
    return {"next": number, "last": number - 1, "ref": ref, "prev": prev}


def resolve(defs: list[dict], given: dict, ctx: dict) -> dict[str, str]:
    """Given values + rendered defaults, checked against the definitions. Raises ValueError."""
    out = dict(given)
    for d in defs:
        n = d["name"]
        v = str(given[n]).strip() if str(given.get(n, "")).strip() else render(d["default"], ctx)
        label = d["label"] or n
        if d["required"] and not v:
            raise ValueError(f"parameter {label} is required")
        if v and d["type"] == "choice" and v not in d["choices"]:
            raise ValueError(f"parameter {label}: {v!r} is not one of {', '.join(d['choices'])}")
        if d["type"] == "bool":
            b = v.lower()
            if b not in BOOL:
                raise ValueError(f"parameter {label}: {v!r} is not true or false")
            v = BOOL[b]
        if v and d["type"] == "number":
            try:
                x = float(v)
            except ValueError:
                raise ValueError(f"parameter {label}: {v!r} is not a number") from None
            if "min" in d and x < d["min"] or "max" in d and x > d["max"]:
                raise ValueError(f"parameter {label}: {v} outside {d.get('min', '…')}–{d.get('max', '…')}")
        if v or n in given:
            out[n] = v[:500]
    return out
