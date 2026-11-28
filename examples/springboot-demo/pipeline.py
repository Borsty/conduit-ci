"""Demo: build a Spring Boot app (Maven + unit tests), build the image, Snyk (dependencies, code, image) in parallel,
deploy to the test environment (Nomad job demo-service-test), Apidog against the test environment,
then deploy to "prod" (job demo-service). Both on the demo Nomad (cluster "demo").

Snyk and Apidog run for real once the secrets SNYK_TOKEN and APIDOG_ACCESS_TOKEN exist
(then set APIDOG_SCENARIO/ENV below to real IDs); without them in FAKE mode (fake="auto"):
Snyk with a sample report, Apidog as real HTTP checks from apidog/cases.json.
Secrets NOMAD_ADDR_DEMO (http://172.17.0.1:4646) and NOMAD_TOKEN.
"""
import time

from conduit import Pipeline
from conduit import kit

APIDOG_SCENARIO, APIDOG_ENV = "000000", None   # placeholder, only used in real mode

p = Pipeline("springboot-demo", image=kit.MAVEN_IMAGE, caches={"m2": "/root/.m2"})


@p.step()
def build(ctx):
    kit.maven(ctx, "verify")
    version = time.strftime("%Y%m%d-%H%M%S")
    ctx.vars["image"] = ctx.docker_build(f"demo-service:{version}", build_args={"VERSION": version})


NOMAD = dict(cluster="demo", addr_secret="NOMAD_ADDR_DEMO", token_secret="NOMAD_TOKEN")
TEST_URL = "http://172.17.0.1:18080"   # fixed port of the test job on the host's docker0


@p.step(needs=[build], image=kit.NOMAD_IMAGE)
def deploy_test(ctx):
    kit.nomad_deploy(ctx, "deploy/demo-service-test.nomad.hcl", vars={"image": ctx.vars["image"]}, **NOMAD)


@p.step(needs=[deploy_test], image=kit.NODE_IMAGE)
def apidog(ctx):
    # Nomad reports "healthy" as soon as the task runs (no Consul): wait for the new version's health endpoint
    ctx.sh(f"for i in $(seq 60); do wget -qO- {TEST_URL}/actuator/health | grep -q UP && exit 0; sleep 2; done; exit 1")
    kit.apidog(ctx, scenario=APIDOG_SCENARIO, environment=APIDOG_ENV, env_vars={"baseUrl": TEST_URL}, fake="auto")


@p.step(image=kit.SNYK_MAVEN_IMAGE)   # no needs: parallel to the build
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
    kit.nomad_deploy(ctx, "deploy/demo-service.nomad.hcl", vars={"image": ctx.vars["image"]}, **NOMAD)
