# Extending the kit and `ctx`

There are three levels, from least to most invasive:

1. **Project helpers**: plain Python next to your `pipeline.py`. No SDK change, nothing to release.
2. **A kit module**: a reusable integration in `sdk/conduit/kit/`, shipped with the SDK.
3. **A new `ctx` method or event kind**: changes `sdk/conduit/runner.py` and, for new events, the server.

Start at level 1. Move a helper into the kit once a second project needs it.

## 1. Project helpers

The loader puts the pipeline file's directory on `sys.path`, so modules next to it can be imported:

```
myproject/
  pipeline.py
  ci_helpers.py
```

```python
# ci_helpers.py
from conduit import StepFailed


def ruff(ctx, path=".", image="python:3.13-alpine"):
    """Lint with ruff, show the number of findings as a badge."""
    rc = ctx.sh(f"pip install -q ruff && ruff check {path} --output-format concise", check=False, image=image)
    ctx.ui.badge("Ruff", "clean" if rc == 0 else "findings", tone="ok" if rc == 0 else "err")
    if rc:
        raise StepFailed("ruff found problems")
```

```python
# pipeline.py
from conduit import Pipeline
from ci_helpers import ruff

p = Pipeline("myproject", image="python:3.13-alpine")


@p.step()
def lint(ctx):
    ruff(ctx, "src")
```

## 2. A kit module

The kit is a set of plain functions. Each takes `ctx` first and only uses the public `ctx` API, so it works
locally, on an agent, with and without Docker. Look at `kit/build.py` (`junit`, `maven`, `gradle`) for the pattern.

Conventions:

| | |
|---|---|
| One module per integration | `sdk/conduit/kit/<name>.py`, e.g. `ec2.py` |
| Commands | `ctx.sh(cmd, env=..., check=False, image=...)`; decide on the exit code yourself and raise `StepFailed` (from `..pipeline`) with a short reason. `check=True` raises too, but with a generic message. |
| Images | Default images as constants in `kit/images.py`; let callers override with an `image=` parameter. |
| Secrets | `ctx.secret("NAME")`, pass them to `ctx.sh` via `env=`, never inside the command string. Values are masked in the log either way, but `env` keeps them out of process lists. Make the secret name a parameter (`token_secret="..."`). |
| Results | Widgets via `ctx.ui.*`; return a dict with the raw numbers so pipelines can decide on them. Keep tables short (`[:25]`). |
| Files | Paths relative to `ctx.workspace`. Reuse `junit(ctx, pattern)` if the tool can write JUnit XML. |
| Demo without an account | Optional `fake="auto"` parameter: `if use_fake(ctx, fake, token_secret): ...` (from `.fake`) switches to canned output when the secret is missing. |
| Export | Import the function in `kit/__init__.py` and add it to `__all__`; add a row to the kit table in [pipelines.md](pipelines.md#the-kit). |

Skeleton:

```python
"""Trivy: scan an image or the workspace for vulnerabilities."""
from __future__ import annotations

import json
import os

from ..pipeline import StepFailed
from .images import TRIVY_IMAGE   # add TRIVY_IMAGE = "aquasec/trivy:0.57.0" to images.py

ORDER = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]


def trivy(ctx, target=".", threshold="HIGH", image=TRIVY_IMAGE) -> dict:
    out = "trivy.json"
    mode = "fs" if os.path.exists(os.path.join(ctx.workspace, target)) else "image"
    rc = ctx.sh(f"trivy {mode} --quiet --format json -o {out} {target}", check=False, image=image)
    if rc:
        raise StepFailed(f"trivy: exit code {rc}")
    with open(os.path.join(ctx.workspace, out)) as f:
        vulns = [v for r in json.load(f).get("Results", []) for v in r.get("Vulnerabilities") or []]
    counts = {s: sum(v["Severity"] == s for v in vulns) for s in ORDER}
    bad = sum(counts[s] for s in ORDER[ORDER.index(threshold):])
    ctx.ui.findings("Trivy", {s.lower(): counts[s] for s in reversed(ORDER)},   # C/H/M/L badges, click: the rows
                    [{"Severity": v["Severity"].lower(), "ID": v["VulnerabilityID"], "Package": v["PkgName"]}
                     for v in vulns], tone="err" if bad else "ok")
    if bad:
        raise StepFailed(f"trivy: {bad} findings at or above {threshold}")
    return counts
```

Test it with a local run, no server needed:

```bash
cd examples && PYTHONPATH=../sdk python3 -m conduit run --offline            # steps in Docker
cd examples && PYTHONPATH=../sdk python3 -m conduit run --no-docker --offline # on the host
```

## 3. Extending `ctx`

### Helpers instead of methods

Most "new ctx features" are better as functions that take `ctx` (levels 1 and 2): no subclass, no SDK change,
and they combine freely. `ctx.vars` carries state between steps, `ctx.params` the run's parameters.

### A new method

`Context` is created by the runner for every step (`Context(run, step)` in `runner.py`), so pipelines cannot
swap in a subclass. A new method goes into `Context` itself. What it can build on:

| | |
|---|---|
| `self.run` | The `Run`: `pipeline`, `workspace`, `vars`, `params`, `client` (`None` offline), `container(image)`, `network()`, `start_service(...)` |
| `self.reporter.emit(kind, **data)` | Send an event to the server (and the console). Masks secrets in all string values. |
| `self.sh(...)` | Runs in the step's container, or on the host with `--no-docker` |
| `self.local` | `True` without a server: degrade gracefully (`ctx.trigger` and `ctx.approve` show how) |
| `self.ui._w(type=..., ...)` | Raw widget; the UI only renders the known types |

Write it so it works in all three modes: offline, on an agent, and with `--no-docker`.

### New widgets and event kinds

Events are a fixed vocabulary between agent and server: `run_start`, `step_start`, `step_end`, `run_end`,
`log`, `ui`, `artifact`, `tests`, `deploy`, `approval` and `route`. The server stores unknown kinds but does nothing with them, and the web UI
only draws the widget types listed in [pipelines.md](pipelines.md#ui-widgets). A new kind or widget therefore
needs three changes together:

1. SDK: the method in `Context`/`UI` that emits it (`runner.py`).
2. Server: an `on_<kind>` method on `_Batch` in `server/conduit_server/runs.py` (`_Batch.add` calls it; `apply_events` feeds `add`) if it changes stored state.
3. UI: rendering in `server/static/app.js` (the run view's widget renderer).

Prefer composing the existing widgets (`table`, `markdown`, `link`) before adding a new type.
