"""conduit – pipelines as Python code.

    from conduit import Pipeline

    p = Pipeline("demo", image="python:3.13-slim")

    @p.step()
    def test(ctx):
        ctx.sh("python -m pytest -q")
        ctx.ui.badge("Tests", "green", tone="ok")

    @p.step(needs=[test], image="alpine:3.20")
    def deploy(ctx):
        ctx.sh("./deploy.sh", env={"TOKEN": ctx.secret("DEPLOY_TOKEN")})

Run locally: ``python -m conduit run pipeline.py`` (see ``python -m conduit --help``).
"""
from .pipeline import Pipeline, Step, StepFailed, StepUnstable  # noqa: F401

__version__ = "0.1.0"
