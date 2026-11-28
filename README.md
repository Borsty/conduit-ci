# cicd

Eigenes kleines CI/CD-Werkzeug: Pipelines sind Python-Skripte, Steps laufen in Docker-Containern,
eine Web-UI zeigt Runs, Logs und was die Pipeline selbst anzeigen will. Läuft unter `https://sjandt.de/CICD/`.

## Teile

| Ordner | Was |
|---|---|
| `sdk/cicd/` | Python-Paket (nur stdlib): DSL (`Pipeline`, `@p.step`), Runner, CLI `python -m cicd` |
| `server/` | Server (nur stdlib + SQLite) mit Login, API für Runner/Agents, Secrets, Web-UI in `static/` |
| `examples/pipeline.py` | Beispiel mit allen Bausteinen |

## Pipeline schreiben

```python
from cicd import Pipeline

p = Pipeline("app", image="python:3.13-slim")

@p.step()
def test(ctx):
    ctx.sh("pip install -e . && pytest -q")
    ctx.ui.badge("Tests", "grün", tone="ok")

@p.step(image="node:22-alpine")
def frontend(ctx):
    ctx.sh("npm ci && npm run build")

@p.step(needs=[test, frontend], when=lambda ctx: not ctx.local)
def deploy(ctx):
    ctx.sh("./deploy.sh", env={"TOKEN": ctx.secret("DEPLOY_TOKEN")})
```

- Pro Image läuft während eines Runs **ein** Container; Steps mit demselben Image teilen ihn ("komplett"),
  Steps mit eigenem Image bekommen einen eigenen ("stepweise"). `image="host"` oder `--no-docker` = ohne Docker.
- Der Projektordner (Ordner der `pipeline.py`) ist im Container `/workspace` (auch `$CICD_WORKSPACE`).
- `ctx.secret(name)`: zuerst Umgebungsvariable `CICD_SECRET_<NAME>`, sonst vom Server (Token). Werte werden im Log zu `•••`.
- `ctx.ui.badge|metric|progress|link|table|markdown|theme`: erscheinen rechts in der Run-Ansicht; `theme(accent=, title=)` färbt sie um.
- `ctx.vars` reicht Werte zwischen Steps weiter, `ctx.local` ist `True` bei Runs ohne Server-Bericht.

## Lokal ausführen

```bash
export PYTHONPATH=~/projects/cicd/sdk          # oder: pip install ~/projects/cicd/sdk (pyproject folgt)
python -m cicd steps                            # Reihenfolge anzeigen
python -m cicd run                              # alles, in Docker
python -m cicd run -s test -s lint              # nur einzelne Steps
python -m cicd run --no-docker --offline        # ohne Docker, ohne Server
python -m cicd login https://sjandt.de/CICD <token>   # einmalig; Token in der UI unter "Agents & Tokens"
python -m cicd run --report                     # Run erscheint in der UI, Secrets vom Server
python -m cicd agent                            # holt Jobs ab, die in der UI gestartet werden
```

## Server

```bash
cd server && CICD_DATA=/tmp/cicd CICD_INSECURE_COOKIE=1 PORT=8811 python3 server.py serve   # http://localhost:8811/CICD/
echo 'langes-passwort' | python3 server.py adduser admin
python3 server.py token laptop
```
