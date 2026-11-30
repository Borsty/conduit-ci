"""Pipeline DSL: pipeline, steps, Docker image per pipeline or step.

``needs``: dependency; the step only runs after the named ones succeeded (otherwise skipped).
``after``: ordering only; the step runs after the named ones, however they ended.
``when``: condition; a callable ``when(ctx) -> bool``, or on build parameters: ``"publish"`` (parameter is true:
true/1/yes/on/any other non-empty text; ``"!publish"`` the opposite), or ``{"env": "prod", "region": ["eu", "us"],
"tag": re.compile(r"v\\d+")}`` (all must match: value, any of a list, regex on the whole value). A skipped step
also skips the steps that ``need`` it.
Unrelated steps run in parallel (up to ``Pipeline(parallel=…)``, default 4; 1 = sequential).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable


class StepFailed(Exception):
    """A step failed (e.g. exit code != 0 in ``ctx.sh``)."""


class StepUnstable(StepFailed):
    """The step did not do its job, but must not fail the run (Jenkins: UNSTABLE): status ``allowed_failure``
    (yellow), steps that need it still run. E.g. a report-only scan that could not run."""


@dataclass
class Step:
    name: str
    fn: Callable
    needs: list[str] = field(default_factory=list)
    after: list[str] = field(default_factory=list)
    image: str | None = None       # None → the pipeline's image; "host" → without Docker
    allow_failure: bool = False
    when: Callable | None = None   # when(ctx) -> bool; False → step is skipped
    title: str = ""                # shown instead of the name in the run view
    description: str = ""          # one line under it; default: first docstring line
    cond: str = ""                 # readable form of a parameter condition (shown in the UI)
    memory: int | None = None      # MB, hard limit of the step's container; None → the agent's default


FALSE = ("", "false", "0", "no", "off")


def param_true(v) -> bool:
    return str(v if v is not None else "").strip().lower() not in FALSE


def condition(when) -> tuple[Callable | None, str]:
    """``when`` as given to ``step`` → (callable, readable text)."""
    if when is None or callable(when):
        return when, ""
    if isinstance(when, str):
        neg, name = when.startswith("!"), when.lstrip("!").strip()
        if not name:
            raise ValueError("when: empty parameter name")
        return (lambda ctx: param_true(ctx.params.get(name)) != neg), f"if {'not ' if neg else ''}{name}"
    if isinstance(when, dict):
        def one(v, want):
            v = "" if v is None else str(v)
            if isinstance(want, re.Pattern):
                return bool(want.fullmatch(v))
            if isinstance(want, (list, tuple, set)):
                return v in {str(w) for w in want}
            if isinstance(want, bool):
                return param_true(v) == want
            return v == str(want)
        show = lambda w: f"/{w.pattern}/" if isinstance(w, re.Pattern) else " | ".join(map(str, w)) if isinstance(w, (list, tuple, set)) else str(w)
        return (lambda ctx: all(one(ctx.params.get(k), w) for k, w in when.items())), \
            "if " + ", ".join(f"{k} = {show(w)}" for k, w in when.items())
    raise TypeError("when: callable, parameter name or {parameter: value}")


class Pipeline:
    def __init__(self, name: str, image: str | None = None, env: dict | None = None, caches: dict | None = None,
                 parallel: int = 4):
        """caches: {"m2": "/root/.m2"} → named Docker volume ``conduit-cache-m2`` in every step container
        (kept between runs, e.g. Maven/Gradle/npm cache)."""
        self.name = name
        self.image = image
        self.env = dict(env or {})
        self.caches = dict(caches or {})
        self.parallel = max(1, int(parallel))
        self.steps: dict[str, Step] = {}
        self.params: list[dict] = []

    def param(self, name: str, type: str = "text", default="", label: str = "", help: str = "", choices=None,
              required: bool = False, min=None, max=None):
        """Declare a build parameter. The server shows it in the job's Build form after the next run (or a scan);
        type: text, textarea, choice, number or bool; defaults may use placeholders such as ``{inc:version|1.0.0}``.
        A parameter of the same name in the job editor wins. Returns ``name``."""
        if any(p["name"] == name for p in self.params):
            raise ValueError(f"parameter {name!r} declared twice")
        d = {"name": name, "type": type, "default": str(default).lower() if isinstance(default, bool) else str(default),
             "label": label, "help": help, "required": required}
        d |= {"choices": list(choices)} if choices else {}
        d |= {k: v for k, v in (("min", min), ("max", max)) if v is not None}
        self.params.append(d)
        return name

    def step(self, name: str | None = None, *, needs=(), after=(), image: str | None = None,
             allow_failure: bool = False, when: Callable | str | dict | None = None, title: str = "", description: str | None = None,
             memory: int | None = None):
        if memory is not None and (not isinstance(memory, int) or isinstance(memory, bool) or memory < 64):
            raise ValueError(f"memory={memory!r}: megabytes as an int, at least 64")

        def deco(fn):
            n = name or fn.__name__
            if n in self.steps:
                raise ValueError(f"Step {n!r} defined twice")
            ref = lambda d: d if isinstance(d, str) else getattr(d, "__conduit_step__", d.__name__)
            desc = description if description is not None else ((fn.__doc__ or "").strip().splitlines() or [""])[0]
            fn_when, cond = condition(when)
            self.steps[n] = Step(n, fn, [ref(d) for d in needs], [ref(d) for d in after], image, allow_failure, fn_when,
                                 title, desc, cond, memory)
            fn.__conduit_step__ = n
            return fn
        return deco

    def order(self) -> list[Step]:
        """Topological order; definition order is kept where possible."""
        done, out, visiting = set(), [], set()

        def visit(n, chain=()):
            if n in done:
                return
            if n not in self.steps:
                raise ValueError(f"unknown step {n!r} in needs/after of {chain[-1] if chain else '?'}")
            if n in visiting:
                raise ValueError("cycle: " + " → ".join((*chain, n)))
            visiting.add(n)
            for d in self.steps[n].needs + self.steps[n].after:
                visit(d, (*chain, n))
            visiting.discard(n)
            done.add(n)
            out.append(self.steps[n])

        for n in self.steps:
            visit(n)
        return out

    def describe(self) -> list[dict]:
        return [{"name": s.name, "needs": s.needs, "after": s.after, "image": s.image or self.image or "host",
                 **({"title": s.title} if s.title else {}), **({"description": s.description} if s.description else {}),
                 **({"when": s.cond} if s.cond else {}), **({"memory": s.memory} if s.memory else {})}
                for s in self.order()]
