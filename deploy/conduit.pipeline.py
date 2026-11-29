"""Conduit deploys itself: build the server image from this repository, roll it out on Nomad, check it is live.

Job in Conduit: repository = this repo's https URL, branch main, file deploy/conduit.pipeline.py, "watch branch" on.
Needs an agent with Docker on the Nomad client (the image is used locally, no registry) and the secret
NOMAD_ADDR. Optional parameters: ``host`` (default: the host of the server the agent talks to, i.e. it updates
itself), ``cluster`` (Deployments page, default ``default``), ``addr_secret``.

Rollback: the Nomad job starts the new version as a canary next to the old one. If the canary does not pass
/api/health in time, Nomad reverts to the last good version (auto_revert) and this run fails. The old server keeps
serving during the rollout, so the run that deploys a server can report to it.

Agent: the last step rebuilds the agent image (tag = git tree hash of ``sdk/``, so commits that do not touch the SDK
change nothing) and rolls out the Nomad job ``conduit-agent`` with ``-detach``: the agent running this step is the
one being replaced, so it cannot wait for the rollout. On Nomad's stop signal the old agent takes no new runs and
exits once this run is reported; the new one starts right after. Only runs when the parameter ``agent_work_dir`` is
set (path of the conduit-work host volume); ``agent_steps_nomad`` (Nomad address for step containers) is optional.
"""
import json
import shlex
import subprocess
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
    """Docker image conduit-server:<commit> from server/."""
    commit = git_meta(ctx.workspace).get("commit") or time.strftime("%Y%m%d-%H%M%S")
    ctx.vars["tag"] = commit
    ctx.docker_build(f"conduit-server:{commit}", context="../server", build_args={"VERSION": commit})
    ctx.ui.badge("Image", f"conduit-server:{commit}", tone="info")


@p.step(needs=[build], image=kit.NOMAD_IMAGE)
def deploy(ctx):
    """Nomad job conduit (server), rolling update."""
    kit.nomad_deploy(ctx, "nomad/conduit-server.nomad.hcl", cluster=ctx.params.get("cluster", "default"),
                     vars={"image_tag": ctx.vars["tag"], "host": host(ctx)},
                     addr_secret=ctx.params.get("addr_secret", "NOMAD_ADDR"), token_secret="NOMAD_TOKEN")


@p.step(needs=[deploy])
def verify(ctx):
    """Public /api/health must report the new version.

    Catches a rollout that Nomad rolled back."""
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


@p.step(needs=[verify], image=kit.NOMAD_IMAGE)
def agent(ctx):
    """Nomad job conduit-agent, only if sdk/ changed.

    New agent image, rolled out detached (see module docstring)."""
    work_dir = ctx.params.get("agent_work_dir")
    if not work_dir:
        ctx.ui.badge("Agent", "not deployed (no agent_work_dir parameter)", tone="info")
        return
    tree = subprocess.run(["git", "rev-parse", "--short=7", "HEAD:sdk"], cwd=ctx.workspace, capture_output=True,
                          text=True).stdout.strip() or ctx.vars["tag"]
    tag = f"sdk-{tree}"
    vars_ = {"image_tag": tag, "server": ctx.server, "work_dir": work_dir}
    if ctx.params.get("agent_steps_nomad"):
        vars_["steps_nomad"] = ctx.params["agent_steps_nomad"]
    env = {"NOMAD_ADDR": ctx.secret(ctx.params.get("addr_secret", "NOMAD_ADDR")), "NOMAD_TOKEN": ctx.secret("NOMAD_TOKEN")}
    args = " ".join(f"-var {shlex.quote(f'{k}={v}')}" for k, v in vars_.items())
    job = "nomad/conduit-agent.nomad.hcl"
    rc = ctx.sh(f"nomad job plan {args} {job}", env=env, check=False)   # 0 = no change, 1 = changes
    if rc == 0:
        ctx.ui.badge("Agent", f"conduit-agent:{tag} already running", tone="ok")
        return
    if rc != 1:
        raise StepFailed(f"nomad job plan: exit code {rc}")
    ctx.docker_build(f"conduit-agent:{tag}", context="../sdk")   # only when the job changes (plan needs no image)
    ctx.deployed("conduit-agent", cluster=ctx.params.get("cluster", "default"), image=f"conduit-agent:{tag}")
    ctx.sh(f"nomad job run -detach {args} {job}", env=env)
    ctx.ui.badge("Agent", f"conduit-agent:{tag} rolling out (replaces the agent running this build)", tone="ok")


# Titles in the flow graph. Set as attributes, not @p.step(title=...), so agents with an older SDK still run this file.
for _n, _t in {"build": "Server image", "deploy": "Deploy server", "verify": "Verify live", "agent": "Agent update"}.items():
    p.steps[_n].title = _t
