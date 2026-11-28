"""Conduit deploys itself: build the server image from this repository, roll it out on Nomad, check it is live.

Job in Conduit: repository = this repo's https URL, branch main, file deploy/conduit.pipeline.py, "watch branch" on.
Needs an agent with Docker on the Nomad client (the image is used locally, no registry) and the secret
NOMAD_ADDR. Optional parameters: ``host`` (default: the host of the server the agent talks to, i.e. it updates
itself), ``cluster`` (Deployments page, default ``default``), ``addr_secret``.

Rollback: the Nomad job starts the new version as a canary next to the old one. If the canary does not pass
/api/health in time, Nomad reverts to the last good version (auto_revert) and this run fails. The old server keeps
serving during the rollout, so the run that deploys a server can report to it.
"""
import json
from urllib.parse import urlparse
import time
import urllib.request

from conduit import Pipeline, StepFailed, kit
from conduit.runner import git_meta

p = Pipeline("conduit", image="host")


def host(ctx) -> str:
    h = ctx.params.get("host") or (urlparse(ctx.server).hostname if ctx.server else None)
    if not h:
        raise StepFailed("parameter host missing (local run without a server)")
    return h


@p.step()
def build(ctx):
    commit = git_meta(ctx.workspace).get("commit") or time.strftime("%Y%m%d-%H%M%S")
    ctx.vars["tag"] = commit
    ctx.docker_build(f"conduit-server:{commit}", context="../server", build_args={"VERSION": commit})
    ctx.ui.badge("Image", f"conduit-server:{commit}", tone="info")


@p.step(needs=[build], image=kit.NOMAD_IMAGE)
def deploy(ctx):
    kit.nomad_deploy(ctx, "nomad/conduit-server.nomad.hcl", cluster=ctx.params.get("cluster", "default"),
                     vars={"image_tag": ctx.vars["tag"], "host": host(ctx)},
                     addr_secret=ctx.params.get("addr_secret", "NOMAD_ADDR"), token_secret="NOMAD_TOKEN")


@p.step(needs=[deploy])
def verify(ctx):
    """The public URL must report the new version (catches a rollout that Nomad rolled back)."""
    url = f"https://{host(ctx)}/api/health"
    seen = None
    for _ in range(30):
        try:
            seen = json.load(urllib.request.urlopen(url, timeout=5))
            if seen.get("ok") and seen.get("version") == ctx.vars["tag"]:
                ctx.ui.badge("Live", ctx.vars["tag"], tone="ok")
                return
        except Exception as e:
            seen = {"error": str(e)}
        time.sleep(5)
    raise StepFailed(f"{url} does not show version {ctx.vars['tag']}: {seen}")
