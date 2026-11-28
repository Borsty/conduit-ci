"""Example pipeline: shows steps, dependencies, images, secrets and UI widgets.

    cd examples && PYTHONPATH=../sdk python3 -m conduit run            # with Docker
    cd examples && PYTHONPATH=../sdk python3 -m conduit run --no-docker # without Docker
"""
from conduit import Pipeline

p = Pipeline("example", image="python:3.13-alpine", env={"PYTHONDONTWRITEBYTECODE": "1"})


@p.step()
def info(ctx):
    ctx.ui.theme(accent="#c9854a", title="Example pipeline")
    ctx.sh("uname -a && python3 --version")
    ctx.vars["version"] = "0.1." + str(len(ctx.workspace) % 10)


@p.step(needs=[info])
def test(ctx):
    rc = ctx.sh("python3 -c \"import sys; print('3 Tests ok'); sys.exit(0)\"", check=False)
    ctx.ui.badge("Tests", "3/3 green" if rc == 0 else "red", tone="ok" if rc == 0 else "err")
    ctx.ui.metric("Coverage", 87.5, unit="%", tone="ok")


@p.step(needs=[info], image="alpine:3.20")
def lint(ctx):
    ctx.sh("echo 'lint: 2 warnings' && ls \"$CONDUIT_WORKSPACE\"")
    ctx.ui.badge("Lint", "2 warnings", tone="warn")


@p.step(needs=[test, lint])
def package(ctx):
    v = ctx.vars["version"]
    ctx.sh(f"mkdir -p /tmp/out && echo 'artifact {v}' > /tmp/out/app-{v}.txt && cat /tmp/out/app-{v}.txt")
    ctx.ui.table("Artifacts", [{"File": f"app-{v}.txt", "Size": "14 B"}])
    ctx.ui.progress("Release checklist", 0.75)


@p.step(needs=[package], when=lambda ctx: not ctx.local, allow_failure=True)
def deploy(ctx):
    """Only on the server/agent, not in local runs; fetches a secret from the server."""
    token = ctx.secret("DEMO_TOKEN")
    ctx.sh("echo deploy with token $DEMO_TOKEN", env={"DEMO_TOKEN": token})  # masked in the log
    ctx.ui.link("View release", "https://example.com/")
    ctx.ui.markdown("**Deploy done.** Version `" + ctx.vars["version"] + "`")
