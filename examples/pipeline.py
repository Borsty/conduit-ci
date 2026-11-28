"""Beispiel-Pipeline: zeigt Steps, Abhängigkeiten, Images, Secrets und UI-Widgets.

    cd examples && PYTHONPATH=../sdk python3 -m cicd run            # mit Docker
    cd examples && PYTHONPATH=../sdk python3 -m cicd run --no-docker # ohne Docker
"""
from cicd import Pipeline

p = Pipeline("beispiel", image="python:3.13-alpine", env={"PYTHONDONTWRITEBYTECODE": "1"})


@p.step()
def info(ctx):
    ctx.ui.theme(accent="#c9854a", title="Beispiel-Pipeline")
    ctx.sh("uname -a && python3 --version")
    ctx.vars["version"] = "0.1." + str(len(ctx.workspace) % 10)


@p.step(needs=[info])
def test(ctx):
    rc = ctx.sh("python3 -c \"import sys; print('3 Tests ok'); sys.exit(0)\"", check=False)
    ctx.ui.badge("Tests", "3/3 grün" if rc == 0 else "rot", tone="ok" if rc == 0 else "err")
    ctx.ui.metric("Coverage", 87.5, unit="%", tone="ok")


@p.step(needs=[info], image="alpine:3.20")
def lint(ctx):
    ctx.sh("echo 'lint: 2 Warnungen' && ls \"$CICD_WORKSPACE\"")
    ctx.ui.badge("Lint", "2 Warnungen", tone="warn")


@p.step(needs=[test, lint])
def package(ctx):
    v = ctx.vars["version"]
    ctx.sh(f"mkdir -p /tmp/out && echo 'artefakt {v}' > /tmp/out/app-{v}.txt && cat /tmp/out/app-{v}.txt")
    ctx.ui.table("Artefakte", [{"Datei": f"app-{v}.txt", "Größe": "14 B"}])
    ctx.ui.progress("Release-Checkliste", 0.75)


@p.step(needs=[package], when=lambda ctx: not ctx.local, allow_failure=True)
def deploy(ctx):
    """Nur auf dem Server/Agent, nicht bei lokalen Runs; holt ein Secret vom Server."""
    token = ctx.secret("DEMO_TOKEN")
    ctx.sh("echo deploy mit Token $DEMO_TOKEN", env={"DEMO_TOKEN": token})  # im Log maskiert
    ctx.ui.link("Release ansehen", "https://sjandt.de/")
    ctx.ui.markdown("**Deploy fertig.** Version `" + ctx.vars["version"] + "`")
