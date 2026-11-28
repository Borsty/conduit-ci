# cicd

Eigenes kleines CI/CD-Werkzeug: Pipelines sind Python-Skripte, Steps laufen in Docker-Containern,
eine Web-UI zeigt Runs, Logs und was die Pipeline selbst anzeigen will. Läuft unter `https://sjandt.de/CICD/`.

## Teile

| Ordner | Was |
|---|---|
| `sdk/cicd/` | Python-Paket (nur stdlib): DSL (`Pipeline`, `@p.step`), Runner, CLI `python -m cicd` |
| `server/` | Server (stdlib + SQLite, `cryptography` für Secrets) mit Login, API für Runner/Agents, Secrets, Web-UI in `static/` |
| `examples/pipeline.py` | Beispiel mit allen Bausteinen |
| `sdk/cicd/kit.py` | Bausteine für Java: `maven`, `gradle`, `junit`, `nomad_deploy`, `apidog` |
| `examples/springboot/` | Spring Boot bauen → als Service starten (+ Postgres) → Apidog → Nomad; mit Beispiel-Nomad-Job |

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
- `@p.step(needs=[…])` = Abhängigkeit (schlägt sie fehl, wird der Step übersprungen), `after=[…]` = nur Reihenfolge (läuft trotzdem, z. B. Aufräumen). Steps ohne Beziehung laufen parallel, höchstens `Pipeline(parallel=4)` gleichzeitig (`1` = nacheinander).
- `ctx.secret(name)`: zuerst Umgebungsvariable `CICD_SECRET_<NAME>`, sonst vom Server (Token). Werte werden im Log zu `•••`.
- Secrets liegen auf dem Server mit AES-256-GCM verschlüsselt (Master-Schlüssel getrennt von der DB, siehe `CLAUDE.md`).
- `ctx.ui.badge|metric|progress|link|table|markdown|theme`: erscheinen rechts in der Run-Ansicht; `theme(accent=, title=)` färbt sie um.
- `ctx.vars` reicht Werte zwischen Steps weiter, `ctx.local` ist `True` bei Runs ohne Server-Bericht.

### Service-Container (App unter Test), Caches, Image-Build

```python
p = Pipeline("kunden-api", image=kit.MAVEN_IMAGE, caches={"m2": "/root/.m2"})   # Volume cicd-cache-m2

@p.step(needs=[build], image="host")
def services(ctx):
    ctx.service("db", "postgres:17-alpine", env={"POSTGRES_PASSWORD": "test"}, wait_log="ready to accept")
    ctx.service("app", ctx.vars["img"], port=8080, wait_http="/actuator/health")   # → http://app:8080
```

- Jeder Run hat ein eigenes Docker-Netz (`cicd-<id>`); Step-Container und Services hängen darin, Services sind über
  ihren Namen erreichbar. Ohne Docker (`--no-docker`) wird `port` auf `127.0.0.1` veröffentlicht.
- `wait_http` prüft im Run-Netz per Wegwerf-Container `busybox:1.36` (`wget`), `wait_log` sucht Text im Container-Log.
- Am Ende des Runs: Service-Logs (letzte 60 Zeilen) ins Log (`svc:<name>`), dann Container und Netz entfernen.
- `ctx.docker_build(tag, context=".", dockerfile=None)` baut aus dem Workspace (läuft auf dem Agent, nicht im Container).
- `kit.nomad_deploy(ctx, jobfile, cluster="prod")` meldet das Deploy; `ctx.docker_build` meldet gebaute Images
  (sonst `ctx.artifact(name)`). Die Seite **Deployments** zeigt beides, dazu pro Nomad-Cluster den Live-Zustand
  (Job-Status, Rollout, Allocations, laufendes Image). Den Zustand liefert ein Agent mit `python -m cicd agent --nomad`
  (Server selbst hat kein Netz nach draußen); Adresse/Token aus den Secrets des Clusters (Standard `NOMAD_ADDR`/`NOMAD_TOKEN`).
- `kit.snyk(ctx, mode, threshold="high")`: Snyk-CLI (`test` Abhängigkeiten, `code` SAST, `container` Image, `iac`), Secret `SNYK_TOKEN`,
  Funde als Widgets (Kennzahl, Schwere, Tabelle), Step schlägt ab `threshold` fehl, `monitor=True` meldet den Stand an Snyk.
  Images: `kit.SNYK_MAVEN_IMAGE`, `SNYK_GRADLE_IMAGE`, `SNYK_NODE_IMAGE` (Abhängigkeiten), `SNYK_IMAGE` (code/container/iac).
- `kit.apidog(...)` ruft `npx apidog-cli run -t <Szenario> -e <Umgebung> --env-var baseUrl=… -r cli,junit` auf
  (Secret `APIDOG_ACCESS_TOKEN`), `kit.nomad_deploy(...)` macht `nomad job plan` + `run` (Secrets `NOMAD_ADDR`,
  `NOMAD_TOKEN`). **Gegen echte Apidog-/Nomad-/Spring-Boot-Umgebungen noch nicht getestet** (Stand 2026-11-28).

## Build-Monitor

`https://sjandt.de/CICD/monitor.html`: Vollbild-Kacheln für alle Pipelines, die auf ihrer Karte mit 📺 markiert sind
(rot blinkt, laufende zeigen Step und Fortschritt gegen die typische Dauer, Aktualisierung alle 5 s). Für einen
Büro-Bildschirm ohne Login unter „Agents & Tokens" einen **Monitor-Link** erzeugen (`monitor.html#key=mon_…`): der
Schlüssel darf nur `/api/monitor` lesen (keine Logs, keine Secrets), steht im URL-Fragment und wird im Browser gespeichert.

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

## SSO mit Keycloak (optional)

Ohne Variablen bleibt es beim Passwort-Login. Mit OIDC erscheint auf der Login-Seite „Anmelden mit Keycloak“:

| Variable | |
|---|---|
| `CICD_OIDC_ISSUER` | z. B. `https://sso.example.de/realms/home` |
| `CICD_OIDC_CLIENT_ID` | Client in Keycloak (Standard Flow an; confidential oder public) |
| `CICD_OIDC_CLIENT_SECRET_FILE` | Datei mit dem Client-Secret (oder `CICD_OIDC_CLIENT_SECRET`; bei public weglassen) |
| `CICD_OIDC_ALLOWED` | optional: kommagetrennte Gruppen/Rollen, eine davon ist Pflicht |
| `CICD_PUBLIC_URL` | öffentliche URL ohne `/CICD`, z. B. `https://sjandt.de` (sonst aus Host/X-Forwarded-Proto) |
| `CICD_OIDC_LABEL` | Button-Text (Standard `Keycloak`) |
| `CICD_OIDC_PASSWORD_LOGIN=0` | Passwort-Login abschalten |

In Keycloak: Valid Redirect URI `<CICD_PUBLIC_URL>/CICD/api/oidc/callback`. Für `CICD_OIDC_ALLOWED` mit Gruppen einen
Mapper „Group Membership“ (Claim `groups`, ins ID-Token) anlegen; Realm-/Client-Rollen werden ohne Mapper erkannt.
SSO-Nutzer heißen in cicd `sso:<preferred_username>` und haben dieselben Rechte wie lokale Nutzer.

## Komplett in Docker (Server + Agent)

```sh
docker compose up -d --build
docker compose exec -T server python server.py adduser admin   # Passwort über stdin
# UI: http://localhost:8000/CICD/   (Port: CICD_PORT=…, Agent-Parallelität: CICD_PARALLEL=…)
```

- Beim ersten Start legt der Server den Master-Schlüssel und ein Agent-Token im Volume `keys` an (`CICD_CREATE_KEY=1`, `CICD_AGENT_TOKEN_FILE`); der Agent liest das Token über `CICD_TOKEN_FILE`. **Volume `keys` sichern**, ohne den Schlüssel sind die Secrets verloren.
- Der Agent startet die Steps über den Docker-Socket des Hosts als Geschwister-Container. Seine Arbeitsverzeichnisse liegen unter `/var/lib/cicd-work`, auf Host und im Container unter demselben Pfad, damit die `-v <workspace>:/workspace`-Mounts auf dem Host auflösen.
- Repos: Git-URLs, oder lokale Pfade unter `/repos/examples/…` (`./examples` ist read-only gemountet; weitere Verzeichnisse in `docker-compose.yml` ergänzen).
- Wer den Socket mountet, gibt dem Agent Root auf dem Host: nur vertrauenswürdige Pipelines.

## Server

```bash
cd server && CICD_DATA=/tmp/cicd CICD_INSECURE_COOKIE=1 PORT=8811 python3 server.py serve   # http://localhost:8811/CICD/
echo 'langes-passwort' | python3 server.py adduser admin
python3 server.py token laptop
```
