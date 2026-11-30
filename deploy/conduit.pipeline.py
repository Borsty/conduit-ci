"""Conduit deploys itself: build the server image from this repository, roll it out on Nomad, check it is live.

Job in Conduit: repository = this repo's https URL, branch main, file deploy/conduit.pipeline.py, "watch branch" on.
Needs an agent with Docker on the Nomad client (the image is used locally, no registry) and the Nomad cluster
configured on the Deployments page (its address and token secrets are set there). Optional parameters: ``host``
(default: the host of the server the agent talks to, i.e. it updates itself), ``cluster`` (default ``default``).

Rollback: the Nomad job starts the new version as a canary next to the old one. If the canary does not pass
/api/health in time, Nomad reverts to the last good version (auto_revert) and this run fails. The old server keeps
serving during the rollout, so the run that deploys a server can report to it.

Image: one ``conduit-ci:<commit>`` (Dockerfile in the repo root) for server and agent. The agent step rolls out
only when ``sdk/`` changed (its git tree hash is kept in the job's meta ``sdk_tree``); otherwise the agent keeps the
image of an earlier build. It rolls out the Nomad job ``conduit-agent`` with ``-detach``: the agent running this step is the
one being replaced, so it cannot wait for the rollout. On Nomad's stop signal the old agent takes no new runs and
exits once this run is reported; the new one starts right after. Only runs when the parameter ``agent_work_dir`` is
set (path of the conduit-work host volume); ``agent_steps_nomad`` (Nomad address for step containers) is optional.

Publish: only when the parameter ``registry`` is set (e.g. ``docker.io/sebastianjandt/conduit-ci``), so start it by
hand with "Build" (the parameters are declared below with ``p.param`` and show up in the Build form); leave its
default empty, or every push would publish. After verify, it waits
for a manual approval (``publish_gate=false`` skips it), then pushes the image (server and agent) as ``<version>``.
``version`` is required. ``registry_secret`` (optional) names a username/password secret for ``docker login``
(Docker Hub: username + access token); the login lives in a temporary Docker config, not on the agent.
"""
import json
import shlex
import subprocess
from urllib.parse import urlparse
import tempfile
import time
import urllib.error
import urllib.request

from conduit import Pipeline, StepFailed, kit
from conduit.pipeline import param_true
from conduit.runner import git_meta

p = Pipeline("conduit", image="host")
# An agent with an older SDK (before p.param) still has to run this file once to roll out the new agent.
_param = getattr(p, "param", lambda *a, **k: None)
_param("registry", label="Publish to registry (empty: don't publish)", help="e.g. docker.io/<user>/conduit-ci")
_param("version", label="Version tag for the registry", help="needed when publishing, e.g. 1.2.0")
_param("registry_secret", label="Registry login secret (username/password)", help="Docker Hub: username + access token")
_param("publish_gate", type="bool", default=True, label="Ask for approval before publishing")


def host(ctx) -> str:
    h = ctx.params.get("host") or (urlparse(ctx.server).hostname if ctx.server else None)
    if not h:
        raise StepFailed("parameter host missing (local run without a server)")
    return h


@p.step()
def build(ctx):
    """Docker image conduit-ci:<commit> (server and agent) from the repo root."""
    commit = git_meta(ctx.workspace).get("commit") or time.strftime("%Y%m%d-%H%M%S")
    ctx.vars["tag"] = commit
    ctx.docker_build(f"conduit-ci:{commit}", context="..", build_args={"VERSION": commit})
    ctx.ui.badge("Image", f"conduit-ci:{commit}", tone="info")


@p.step(needs=[build], image=kit.NOMAD_IMAGE)
def deploy(ctx):
    """Nomad job conduit (server), rolling update."""
    kit.nomad_deploy(ctx, "nomad/conduit-server.nomad.hcl", cluster=ctx.params.get("cluster", "default"),
                     vars={"image_tag": ctx.vars["tag"], "host": host(ctx)})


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
    tag = ctx.vars["tag"]
    vars_ = {"image_tag": tag, "sdk_tree": tree, "server": ctx.server, "work_dir": work_dir}
    if ctx.params.get("agent_steps_nomad"):
        vars_["steps_nomad"] = ctx.params["agent_steps_nomad"]
    if hasattr(ctx, "cluster"):
        c = ctx.cluster(ctx.params.get("cluster", "default"))   # configured on the Deployments page
    else:   # agent whose SDK predates ctx.cluster: this very step is what updates it
        c = {"addr_secret": "NOMAD_ADDR", "token_secret": "NOMAD_TOKEN"}
    env = {"NOMAD_ADDR": ctx.secret(c["addr_secret"])}
    if c["token_secret"]:
        env["NOMAD_TOKEN"] = ctx.secret(c["token_secret"])
    args = " ".join(f"-var {shlex.quote(f'{k}={v}')}" for k, v in vars_.items())
    running = running_sdk_tree(env)
    if running == tree:
        ctx.ui.badge("Agent", f"sdk/ unchanged ({tree}), agent not restarted", tone="ok")
        return
    ctx.log(f"Agent: sdk/ {running or '(unknown)'} -> {tree}")
    ctx.deployed("conduit-agent", cluster=ctx.params.get("cluster", "default"), image=f"conduit-ci:{tag}")
    match = getattr(getattr(kit, "nomad", None), "_matching_image", None)   # nomad CLI of the cluster's version, as kit.nomad_deploy
    ctx.sh(f"nomad job run -detach {args} nomad/conduit-agent.nomad.hcl", env=env,
           image=match(ctx, env) if match else kit.NOMAD_IMAGE)
    ctx.ui.badge("Agent", f"conduit-ci:{tag} rolling out (replaces the agent running this build)", tone="ok")


def running_sdk_tree(env) -> str | None:
    """meta.sdk_tree of the registered conduit-agent job, None if the job or the meta is missing."""
    req = urllib.request.Request(env["NOMAD_ADDR"].rstrip("/") + "/v1/job/conduit-agent",
                                 headers={"X-Nomad-Token": env["NOMAD_TOKEN"]})
    try:
        return (json.load(urllib.request.urlopen(req, timeout=10)).get("Meta") or {}).get("sdk_tree") or None
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise StepFailed(f"Nomad: reading job conduit-agent failed: HTTP {e.code}")


def registry_host(repo: str) -> str:
    first = repo.split("/")[0]
    return first if "/" in repo and ("." in first or ":" in first or first == "localhost") else "docker.io"


@p.step(needs=[verify], when="registry")
def publish(ctx):
    """Push the image to a registry as <version> (manual gate)."""
    repo, version = ctx.params["registry"].strip(), (ctx.params.get("version") or "").strip()
    if not version or not all(c.isalnum() or c in "._-" for c in version) or len(version) > 128:
        raise StepFailed("parameter version missing or invalid (letters, digits, . _ -)")
    if param_true(ctx.params.get("publish_gate", "true")):
        ctx.approve(f"Publish commit {ctx.vars['tag']} as {repo}:{version}?")
    with tempfile.TemporaryDirectory(prefix="conduit-docker-") as cfg:
        env = {"DOCKER_CONFIG": cfg}
        if ctx.params.get("registry_secret"):
            user, pw = ctx.login(ctx.params["registry_secret"])
            ctx.sh(f"printf %s \"$REG_PW\" | docker login {shlex.quote(registry_host(repo))} "
                   f"-u {shlex.quote(user)} --password-stdin", env={**env, "REG_PW": pw})
        # Publish the image that was deployed and verified, no rebuild: one ENV layer on top so the UI and
        # /api/health report "<version> (<commit>)" instead of the bare commit. Files stay identical.
        built, dest = f"conduit-ci:{ctx.vars['tag']}", f"{repo}:{version}"
        df = f'FROM {built}\nENV CONDUIT_VERSION="{version} ({ctx.vars["tag"]})"\n'
        # Only <version>: no "latest", registries with immutable tags refuse to overwrite it.
        ctx.sh(f"printf {shlex.quote(df)} | docker build -q -t {shlex.quote(dest)} -")
        ctx.sh(f"docker push {shlex.quote(dest)}", env=env)
        ctx.sh(f"docker rmi {shlex.quote(dest)}", check=False)   # keep the agent's image store small
    ctx.ui.badge("Published", f"{repo}:{version}", tone="ok")


# Titles in the run view. Set as attributes, not @p.step(title=...), so agents with an older SDK still run this file.
for _n, _t in {"build": "Server image", "deploy": "Deploy server", "verify": "Verify live", "agent": "Agent update",
           "publish": "Publish image"}.items():
    p.steps[_n].title = _t
