"""Shared pipeline of the shop microservices (catalog, cart): build once, promote the same image.

Parameters (from the release via ``ctx.trigger`` or via ▶ in the UI):
  target  = test | prod | (empty: both, a standalone run with its own decision matrix)
  version = image tag; if missing, the current time. ``target=prod`` doesn't rebuild but takes ``<svc>:<version>``.
  gated=1 = approval already happened in the release, no matrix here.
"""
import time

from conduit import Pipeline, kit
from conduit.pipeline import StepFailed

NOMAD = dict(cluster="shop", addr_secret="NOMAD_ADDR_DEMO", token_secret="NOMAD_TOKEN")
HOST = "http://172.17.0.1"   # docker0 of the host, fixed ports of the Nomad jobs


def target(ctx):
    return ctx.params.get("target", "")


def make(svc: str, test_port: int) -> Pipeline:
    p = Pipeline(f"shop-{svc}", image=kit.PYTHON_IMAGE)

    def version(ctx):
        return ctx.params.get("version") or ctx.vars.setdefault("version", time.strftime("%Y%m%d-%H%M%S"))

    @p.step(when=lambda ctx: target(ctx) != "prod")
    def build(ctx):
        ctx.sh("python -B app.py --selftest")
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
            raise StepFailed("test environment not green")
        if target(ctx) == "" and ctx.params.get("gated") != "1":
            kit.gate(ctx, f"shop-{svc} to prod")
        image = ctx.vars.get("image") or f"shop-{svc}:{version(ctx)}"   # build once: the same image as in test
        kit.nomad_deploy(ctx, "deploy/prod.nomad.hcl", vars={"image": image}, job=f"shop-{svc}", **NOMAD)

    return p
