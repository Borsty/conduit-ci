"""Gemeinsame Pipeline der Shop-Microservices (catalog, cart): einmal bauen, dasselbe Image befördern.

Parameter (vom Release über ``ctx.trigger`` oder per ▶ in der UI):
  target  = test | prod | (leer: beides, Einzel-Run mit eigener Entscheidungsmatrix)
  version = Image-Tag; fehlt er, ist es die Uhrzeit. ``target=prod`` baut nicht neu, sondern nimmt ``<svc>:<version>``.
  gated=1 = Freigabe ist schon im Release passiert, hier keine Matrix.
"""
import time

from cicd import Pipeline, kit
from cicd.pipeline import StepFailed

NOMAD = dict(cluster="shop", addr_secret="NOMAD_ADDR", token_secret=None)
HOST = "http://172.17.0.1"   # docker0 auf Claude-Bridge, feste Ports der Nomad-Jobs


def target(ctx):
    return ctx.params.get("target", "")


def make(svc: str, test_port: int) -> Pipeline:
    p = Pipeline(f"shop-{svc}", image=kit.PYTHON_IMAGE)

    def version(ctx):
        return ctx.params.get("version") or ctx.vars.setdefault("version", time.strftime("%Y%m%d-%H%M%S"))

    @p.step(when=lambda ctx: target(ctx) != "prod")
    def build(ctx):
        ctx.sh("python -m py_compile app.py && python app.py --selftest")
        ctx.vars["image"] = ctx.docker_build(f"shop-{svc}:{version(ctx)}", build_args={"VERSION": version(ctx)})

    @p.step(needs=[build], image=kit.NOMAD_IMAGE)
    def deploy_test(ctx):
        kit.nomad_deploy(ctx, "deploy/test.nomad.hcl", vars={"image": ctx.vars["image"]}, job=f"shop-{svc}-test", **NOMAD)

    @p.step(needs=[deploy_test])
    def apidog(ctx):
        url = f"{HOST}:{test_port}"
        ctx.sh(f"for i in $(seq 60); do wget -qO- {url}/health | grep -q {version(ctx)} && exit 0; sleep 2; done; exit 1")
        kit.apidog(ctx, env_vars={"baseUrl": url}, fake=True)
        ctx.vars["tested"] = True

    @p.step(after=[apidog], image="host", when=lambda ctx: target(ctx) == "" and ctx.params.get("gated") != "1")
    def matrix(ctx):
        kit.route(ctx)

    def to_prod(ctx):
        if target(ctx) == "test":
            return False
        if target(ctx) == "prod" or ctx.params.get("gated") == "1":
            return True
        return kit.not_manual(ctx)

    @p.step(after=[apidog, matrix], image=kit.NOMAD_IMAGE, when=to_prod)
    def deploy_prod(ctx):
        if target(ctx) == "" and not ctx.vars.get("tested"):
            raise StepFailed("Testumgebung nicht grün")
        if target(ctx) == "" and ctx.params.get("gated") != "1":
            kit.gate(ctx, f"shop-{svc} nach Prod")
        image = ctx.vars.get("image") or f"shop-{svc}:{version(ctx)}"   # build once: dasselbe Image wie im Test
        kit.nomad_deploy(ctx, "deploy/prod.nomad.hcl", vars={"image": image}, job=f"shop-{svc}", **NOMAD)

    return p
