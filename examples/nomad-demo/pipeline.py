"""Demo: build an image and deploy it to a single-node Nomad ("Deployments" page, cluster "demo").

Secrets: NOMAD_ADDR_DEMO (http://172.17.0.1:4646) and NOMAD_TOKEN (ACL token with write access).
Each run builds a new tag; Nomad rolls out the two allocations one after the other.
"""
import time

from conduit import Pipeline
from conduit import kit

p = Pipeline("nomad-demo", image="host")


@p.step()
def build(ctx):
    version = time.strftime("%Y%m%d-%H%M%S")
    ctx.vars["image"] = ctx.docker_build(f"nomad-demo:{version}", build_args={"VERSION": version})


@p.step(needs=[build], image=kit.NOMAD_IMAGE)
def deploy(ctx):
    kit.nomad_deploy(ctx, "deploy/nomad-demo.nomad.hcl", vars={"image": ctx.vars["image"]}, cluster="demo",
                     addr_secret="NOMAD_ADDR_DEMO", token_secret="NOMAD_TOKEN")
