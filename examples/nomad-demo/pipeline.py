"""Demo: Image bauen und auf den Ein-Knoten-Nomad auf Claude-Bridge deployen (Seite „Deployments“, Cluster „demo“).

Secret: NOMAD_ADDR_DEMO (http://172.17.0.1:4646). Kein Token: der Demo-Nomad hat keine ACLs.
Jeder Run baut ein neues Tag, Nomad rollt die zwei Allocations nacheinander aus.
"""
import time

from cicd import Pipeline
from cicd import kit

p = Pipeline("nomad-demo", image="host")


@p.step()
def build(ctx):
    version = time.strftime("%Y%m%d-%H%M%S")
    ctx.vars["image"] = ctx.docker_build(f"nomad-demo:{version}", build_args={"VERSION": version})


@p.step(needs=[build], image=kit.NOMAD_IMAGE)
def deploy(ctx):
    kit.nomad_deploy(ctx, "deploy/nomad-demo.nomad.hcl", vars={"image": ctx.vars["image"]}, cluster="demo",
                     addr_secret="NOMAD_ADDR_DEMO", token_secret=None)
