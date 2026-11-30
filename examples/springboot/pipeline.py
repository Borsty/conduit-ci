"""Example: build a Spring Boot module, start it as a container, test it with Apidog, deploy to Nomad.

Matches the Jenkins pattern "start the container locally and run Apidog against it":
``ctx.service`` starts the app (and e.g. a database) in the run's Docker network; the Apidog step
reaches it at ``http://app:8080``. After the run all containers and the network are removed.

In parallel, Snyk checks the Maven dependencies, the code and the built image.

Needs secrets SNYK_TOKEN and APIDOG_ACCESS_TOKEN, and a Nomad cluster "prod" on the Deployments page (its address and
token secrets, e.g. NOMAD_ADDR and NOMAD_TOKEN). Deploying needs a run started by the server.
The scenario/environment IDs below are placeholders.
"""
from conduit import Pipeline
from conduit import kit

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
    kit.apidog(ctx, scenario="123456", environment="7890", base_url="http://app:8080")


@p.step(image=kit.SNYK_MAVEN_IMAGE)   # no needs: runs parallel to the build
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
