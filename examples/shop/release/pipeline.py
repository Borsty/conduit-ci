"""Release des Workspace „shop“: alle Services in Test, Gesamttest, Entscheidungsmatrix, dann Prod.

1. ``test``:    shop-catalog und shop-cart parallel bauen (einmal, Tag = Version), in Test deployen, je Apidog
2. ``e2e``:     Apidog über alle Services zusammen (Fake-Prüfungen gegen beide Test-URLs)
3. ``matrix``:  Weg nach Prod aus den Ticket-Feldern (▶ Parameter, z. B. issue_type=bug severity=minor points=2)
4. ``prod``:    nur wenn nicht Manuell; Knopfdruck wartet auf Freigabe; danach dieselben Images nach Prod,
                erst catalog, dann cart (Reihenfolge, weil cart auf catalog aufbaut)
"""
import json, os, time

from cicd import Pipeline, kit

SERVICES = ("shop-catalog", "shop-cart")
p = Pipeline("shop-release", image=kit.PYTHON_IMAGE)


@p.step(image="host")
def test(ctx):
    ctx.vars["version"] = ctx.params.get("version") or time.strftime("%Y%m%d-%H%M%S")
    ctx.trigger(*SERVICES, params={"target": "test", "version": ctx.vars["version"]})


@p.step(needs=[test])
def e2e(ctx):
    for s, port in (("shop-catalog", 18081), ("shop-cart", 18082)):   # je Service gegen seine Test-URL
        f = f".cicd/e2e-{s}.json"
        os.makedirs(os.path.join(ctx.workspace, ".cicd"), exist_ok=True)
        with open(os.path.join(ctx.workspace, f), "w", encoding="utf-8") as fh:
            json.dump([{"name": f"{s} läuft in Version {ctx.vars['version']}", "path": "/health",
                        "contains": ctx.vars["version"]}], fh)
        kit.apidog(ctx, env_vars={"baseUrl": f"http://172.17.0.1:{port}"}, fake=True, cases=f, out=f"reports/e2e-{s}")


@p.step(needs=[e2e], image="host")
def matrix(ctx):
    kit.route(ctx)


@p.step(needs=[matrix], image="host", when=kit.not_manual)
def prod(ctx):
    kit.gate(ctx, f"Shop-Release {ctx.vars['version']} nach Prod")
    for s in SERVICES:   # nacheinander; parallel wäre ctx.trigger(*SERVICES, …)
        ctx.trigger(s, params={"target": "prod", "version": ctx.vars["version"]})
