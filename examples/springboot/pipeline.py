"""Beispiel: Spring-Boot-Modul bauen, als Container starten, mit Apidog testen, auf Nomad deployen.

Entspricht dem Jenkins-Muster "lokal Container starten und Apidog dagegen laufen lassen":
``ctx.service`` startet die App (und z. B. eine Datenbank) im Docker-Netz des Runs, der Apidog-Step
erreicht sie unter ``http://app:8080``. Nach dem Run werden alle Container und das Netz entfernt.

Snyk prüft parallel dazu die Maven-Abhängigkeiten, den Code und das gebaute Image.

Braucht Secrets: SNYK_TOKEN, APIDOG_ACCESS_TOKEN, NOMAD_ADDR, NOMAD_TOKEN (lokal z. B. als CICD_SECRET_NOMAD_ADDR).
Szenario-/Umgebungs-IDs unten sind Platzhalter.
"""
from cicd import Pipeline
from cicd import kit

p = Pipeline("demo-service", image=kit.MAVEN_IMAGE, caches={"m2": "/root/.m2"})


@p.step()
def build(ctx):
    kit.maven(ctx, "verify")
    ctx.vars["image"] = ctx.docker_build(f"demo-service:{ctx.vars.get('version', 'ci')}")


@p.step(needs=[build], image="host")
def services(ctx):
    ctx.service("db", "postgres:17-alpine", env={"POSTGRES_PASSWORD": "test", "POSTGRES_DB": "demo"},
                port=5432, wait_log="ready to accept connections")
    ctx.service("app", ctx.vars["image"], port=8080, wait_http="/actuator/health",
                env={"SPRING_DATASOURCE_URL": "jdbc:postgresql://db:5432/demo",
                     "SPRING_DATASOURCE_USERNAME": "postgres", "SPRING_DATASOURCE_PASSWORD": "test"})


@p.step(needs=[services], image=kit.NODE_IMAGE)
def apidog(ctx):
    kit.apidog(ctx, scenario="123456", environment="7890", env_vars={"baseUrl": "http://app:8080"})


@p.step(image=kit.SNYK_MAVEN_IMAGE)   # ohne needs: läuft parallel zum Build
def snyk_deps(ctx):
    kit.snyk(ctx, "test", threshold="high", monitor=not ctx.local)


@p.step(image=kit.SNYK_IMAGE)
def snyk_code(ctx):
    kit.snyk(ctx, "code", threshold="high")


@p.step(needs=[build], image=kit.SNYK_IMAGE)
def snyk_image(ctx):
    kit.snyk(ctx, "container", target=ctx.vars["image"], threshold="critical", args="--file=Dockerfile")


@p.step(needs=[apidog, snyk_deps, snyk_code, snyk_image], image=kit.NOMAD_IMAGE, when=lambda ctx: not ctx.local)
def deploy(ctx):
    kit.nomad_deploy(ctx, "deploy/demo-service.nomad.hcl", vars={"image": ctx.vars["image"]}, cluster="prod")
