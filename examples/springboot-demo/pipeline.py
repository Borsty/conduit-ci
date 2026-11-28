"""Demo: Spring-Boot-App bauen (Maven + Unit-Tests), Image bauen, als Container starten, Apidog dagegen,
Snyk (Abhängigkeiten, Code, Image) parallel, danach Deploy auf den Demo-Nomad (Cluster „demo“).

Snyk und Apidog laufen echt, sobald die Secrets SNYK_TOKEN bzw. APIDOG_ACCESS_TOKEN existieren
(dann APIDOG_SCENARIO/ENV unten auf echte IDs setzen); ohne sie im FAKE-Modus (fake="auto"):
Snyk mit Beispielbericht, Apidog als echte HTTP-Prüfungen aus apidog/cases.json.
Secret NOMAD_ADDR_DEMO (http://172.17.0.1:4646), kein Token.
"""
import time

from cicd import Pipeline
from cicd import kit

APIDOG_SCENARIO, APIDOG_ENV = "000000", None   # Platzhalter, nur im echten Modus genutzt

p = Pipeline("springboot-demo", image=kit.MAVEN_IMAGE, caches={"m2": "/root/.m2"})


@p.step()
def build(ctx):
    kit.maven(ctx, "verify")
    version = time.strftime("%Y%m%d-%H%M%S")
    ctx.vars["image"] = ctx.docker_build(f"demo-service:{version}", build_args={"VERSION": version})


@p.step(needs=[build], image="host")
def start(ctx):
    ctx.service("app", ctx.vars["image"], port=8080, wait_http="/actuator/health")


@p.step(needs=[start], image=kit.NODE_IMAGE)
def apidog(ctx):
    kit.apidog(ctx, scenario=APIDOG_SCENARIO, environment=APIDOG_ENV, env_vars={"baseUrl": "http://app:8080"}, fake="auto")


@p.step(image=kit.SNYK_MAVEN_IMAGE)   # ohne needs: parallel zum Build
def snyk_deps(ctx):
    kit.snyk(ctx, "test", threshold="high", fake="auto")


@p.step(image=kit.SNYK_IMAGE)
def snyk_code(ctx):
    kit.snyk(ctx, "code", threshold="high", fake="auto")


@p.step(needs=[build], image=kit.SNYK_IMAGE)
def snyk_image(ctx):
    kit.snyk(ctx, "container", target=ctx.vars["image"], threshold="critical", args="--file=Dockerfile", fake="auto")


@p.step(needs=[apidog, snyk_deps, snyk_code, snyk_image], image=kit.NOMAD_IMAGE)
def deploy(ctx):
    kit.nomad_deploy(ctx, "deploy/demo-service.nomad.hcl", vars={"image": ctx.vars["image"]}, cluster="demo",
                     addr_secret="NOMAD_ADDR_DEMO", token_secret=None)
