"""Release of the "shop" workspace: all services to test, end-to-end test, decision matrix, then prod.

1. ``test``:    build shop-catalog and shop-cart in parallel (once, tag = version), deploy to test, Apidog for each
2. ``e2e``:     Apidog across all services together (fake checks against both test URLs)
3. ``matrix``:  path to prod from the ticket fields (▶ parameters, e.g. issue_type=bug severity=minor points=2)
4. ``prod``:    only if not manual; button waits for approval; then the same images to prod,
                catalog first, then cart (order matters because cart builds on catalog)
"""
import json, os, time

from conduit import Pipeline, kit

SERVICES = ("shop-catalog", "shop-cart")
p = Pipeline("shop-release", image=kit.PYTHON_IMAGE)


@p.step(image="host")
def test(ctx):
    ctx.vars["version"] = ctx.params.get("version") or time.strftime("%Y%m%d-%H%M%S")
    ctx.trigger(*SERVICES, params={"target": "test", "version": ctx.vars["version"]})


@p.step(needs=[test])
def e2e(ctx):
    for s, port in (("shop-catalog", 18081), ("shop-cart", 18082)):   # each service against its test URL
        f = f".conduit/e2e-{s}.json"
        os.makedirs(os.path.join(ctx.workspace, ".conduit"), exist_ok=True)
        with open(os.path.join(ctx.workspace, f), "w", encoding="utf-8") as fh:
            json.dump([{"name": f"{s} runs version {ctx.vars['version']}", "path": "/health",
                        "contains": ctx.vars["version"]}], fh)
        kit.apidog(ctx, env_vars={"baseUrl": f"http://172.17.0.1:{port}"}, fake=True, cases=f, out=f"reports/e2e-{s}")


@p.step(needs=[e2e], image="host")
def matrix(ctx):
    kit.route(ctx)


@p.step(needs=[matrix], image="host", when=kit.not_manual)
def prod(ctx):
    kit.gate(ctx, f"Shop-Release {ctx.vars['version']} to prod")
    for s in SERVICES:   # one after the other; in parallel it would be ctx.trigger(*SERVICES, …)
        ctx.trigger(s, params={"target": "prod", "version": ctx.vars["version"]})
