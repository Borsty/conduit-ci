"""cicd – Pipelines als Python-Code.

    from cicd import Pipeline

    p = Pipeline("demo", image="python:3.13-slim")

    @p.step()
    def test(ctx):
        ctx.sh("python -m pytest -q")
        ctx.ui.badge("Tests", "grün", tone="ok")

    @p.step(needs=[test], image="alpine:3.20")
    def deploy(ctx):
        ctx.sh("./deploy.sh", env={"TOKEN": ctx.secret("DEPLOY_TOKEN")})

Lokal ausführen: ``python -m cicd run pipeline.py`` (siehe ``python -m cicd --help``).
"""
from .pipeline import Pipeline, Step, StepFailed  # noqa: F401

__version__ = "0.1.0"
