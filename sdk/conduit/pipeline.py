"""Pipeline DSL: pipeline, steps, Docker image per pipeline or step.

``needs``: dependency; the step only runs after the named ones succeeded (otherwise skipped).
``after``: ordering only; the step runs after the named ones, however they ended.
Unrelated steps run in parallel (up to ``Pipeline(parallel=…)``, default 4; 1 = sequential).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable


class StepFailed(Exception):
    """A step failed (e.g. exit code != 0 in ``ctx.sh``)."""


@dataclass
class Step:
    name: str
    fn: Callable
    needs: list[str] = field(default_factory=list)
    after: list[str] = field(default_factory=list)
    image: str | None = None       # None → the pipeline's image; "host" → without Docker
    allow_failure: bool = False
    when: Callable | None = None   # when(ctx) -> bool; False → step is skipped
    title: str = ""                # shown instead of the name in the flow graph
    description: str = ""          # one line under it; default: first docstring line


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

    def step(self, name: str | None = None, *, needs=(), after=(), image: str | None = None,
             allow_failure: bool = False, when: Callable | None = None, title: str = "", description: str | None = None):
        def deco(fn):
            n = name or fn.__name__
            if n in self.steps:
                raise ValueError(f"Step {n!r} defined twice")
            ref = lambda d: d if isinstance(d, str) else getattr(d, "__conduit_step__", d.__name__)
            desc = description if description is not None else ((fn.__doc__ or "").strip().splitlines() or [""])[0]
            self.steps[n] = Step(n, fn, [ref(d) for d in needs], [ref(d) for d in after], image, allow_failure, when,
                                 title, desc)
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
                 **({"title": s.title} if s.title else {}), **({"description": s.description} if s.description else {})}
                for s in self.order()]
