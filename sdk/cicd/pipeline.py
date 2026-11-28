"""Pipeline-DSL: Pipeline, Steps, Docker-Image pro Pipeline oder Step.

``needs``: Abhängigkeit, Step läuft erst nach Erfolg der genannten (sonst übersprungen).
``after``: nur Reihenfolge, Step läuft nach den genannten, egal wie sie ausgingen.
Steps ohne Beziehung zueinander laufen parallel (bis ``Pipeline(parallel=…)``, Standard 4; 1 = nacheinander).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable


class StepFailed(Exception):
    """Ein Step ist fehlgeschlagen (z. B. Exit-Code != 0 in ``ctx.sh``)."""


@dataclass
class Step:
    name: str
    fn: Callable
    needs: list[str] = field(default_factory=list)
    after: list[str] = field(default_factory=list)
    image: str | None = None       # None → Image der Pipeline; "host" → ohne Docker
    allow_failure: bool = False
    when: Callable | None = None   # when(ctx) -> bool; False → Step wird übersprungen


class Pipeline:
    def __init__(self, name: str, image: str | None = None, env: dict | None = None, caches: dict | None = None,
                 parallel: int = 4):
        """caches: {"m2": "/root/.m2"} → benanntes Docker-Volume ``cicd-cache-m2`` in jedem Step-Container
        (bleibt zwischen Runs erhalten, z. B. Maven-/Gradle-/npm-Cache)."""
        self.name = name
        self.image = image
        self.env = dict(env or {})
        self.caches = dict(caches or {})
        self.parallel = max(1, int(parallel))
        self.steps: dict[str, Step] = {}

    def step(self, name: str | None = None, *, needs=(), after=(), image: str | None = None,
             allow_failure: bool = False, when: Callable | None = None):
        def deco(fn):
            n = name or fn.__name__
            if n in self.steps:
                raise ValueError(f"Step {n!r} doppelt definiert")
            ref = lambda d: d if isinstance(d, str) else getattr(d, "__cicd_step__", d.__name__)
            self.steps[n] = Step(n, fn, [ref(d) for d in needs], [ref(d) for d in after], image, allow_failure, when)
            fn.__cicd_step__ = n
            return fn
        return deco

    def order(self) -> list[Step]:
        """Topologische Reihenfolge; Definitionsreihenfolge bleibt erhalten, wo möglich."""
        done, out, visiting = set(), [], set()

        def visit(n, chain=()):
            if n in done:
                return
            if n not in self.steps:
                raise ValueError(f"Unbekannter Step {n!r} in needs/after von {chain[-1] if chain else '?'}")
            if n in visiting:
                raise ValueError("Zyklus: " + " → ".join((*chain, n)))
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
        return [{"name": s.name, "needs": s.needs, "after": s.after, "image": s.image or self.image or "host"} for s in self.order()]
