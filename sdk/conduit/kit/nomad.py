"""Nomad deploys (``nomad job run``) with deployment reporting for the Deployments page."""
from __future__ import annotations

import os
import shlex

from ..pipeline import StepFailed
from .images import NOMAD_IMAGE


def nomad_deploy(ctx, jobfile: str, vars: dict | None = None, cluster: str = "default", image: str | None = None,
                 plan_only: bool = False, job: str | None = None, namespace: str | None = None,
                 image_ref: str | None = None, fill: str | None = None, fill_secret: str | None = None):
    """``nomad job plan`` + ``nomad job run`` with ``-var`` on a configured cluster.

    ``cluster``: a Nomad cluster configured on the Deployments page in the run's workspace; its address and token
    secrets are set there, not in the pipeline. An unknown cluster fails the step.
    ``fill``: placeholder regex (group 1 = key, e.g. ``kit.placeholders.JENKINS`` for ``{{PROPERTY_X}}``); the job
    file is first filled from the cluster's properties (plus the properties secret ``fill_secret``), see
    ``kit.fill_placeholders``. Off by default: Nomad's own ``template`` blocks use ``{{ }}`` too.
    ``job``: Nomad job ID, default: from ``job "…"`` in the file. The deployed image (Deployments page) is
    ``image_ref``, else ``vars["image"]``: use ``image_ref`` when the job file has no ``image`` variable
    (``image`` is the image of the nomad CLI).
    ``image``: image of the nomad CLI; default: ``hashicorp/nomad:<version>`` of the cluster's Nomad (read from
    ``/v1/agent/self``, the token needs ``agent { policy = "read" }``), else ``NOMAD_IMAGE``."""
    c = ctx.cluster(cluster)
    if fill:
        from .placeholders import fill_placeholders
        jobfile = fill_placeholders(ctx, jobfile, secret=fill_secret, pattern=fill, cluster=cluster)
    env = {"NOMAD_ADDR": ctx.secret(c["addr_secret"])}
    if c["token_secret"]:   # "": cluster without ACLs (Nomad would reject any non-UUID token)
        env["NOMAD_TOKEN"] = ctx.secret(c["token_secret"])
    if namespace:
        env["NOMAD_NAMESPACE"] = namespace
    if env["NOMAD_ADDR"].startswith("https") and (ca := _ca_bundle(ctx)):
        env["SSL_CERT_FILE"] = ca   # hashicorp/nomad has no CA certificates: even a public (e.g. ACM) cert fails
    image = image or _matching_image(ctx, env)
    var_args = " ".join(f"-var {shlex.quote(f'{k}={v}')}" for k, v in (vars or {}).items())
    job_id = job or _nomad_job_id(os.path.join(ctx.workspace, jobfile))
    job = shlex.quote(jobfile)
    # plan: exit 0 = no change, 1 = changes, 255 = error
    rc = ctx.sh(f"nomad job plan {var_args} {job}", env=env, check=False, image=image)
    if rc not in (0, 1):
        raise StepFailed(f"nomad job plan: Exit-Code {rc}")
    if plan_only:
        ctx.ui.badge("Nomad", "plan only", tone="info")
        return
    # report before the run: `nomad job run` waits for the rollout to finish, the "Deployments" page should show it live
    ctx.deployed(job_id or os.path.basename(jobfile).split(".")[0], cluster=cluster, image=image_ref or (vars or {}).get("image"),
                 namespace=namespace or "default")
    ctx.sh(f"nomad job run {var_args} {job}", env=env, image=image)
    ctx.ui.badge("Nomad", os.path.basename(jobfile) + " deployed", tone="ok")
    if env["NOMAD_ADDR"].startswith("http"):
        ctx.ui.link("Nomad UI", env["NOMAD_ADDR"].rstrip("/") + "/ui/jobs")


def _matching_image(ctx, env: dict) -> str:
    """``hashicorp/nomad:<version>`` of the Nomad agent at NOMAD_ADDR (runs on the agent host, not in a container)."""
    import json
    import re
    import urllib.request
    req = urllib.request.Request(env["NOMAD_ADDR"].rstrip("/") + "/v1/agent/self",
                                 headers={"X-Nomad-Token": env["NOMAD_TOKEN"]} if "NOMAD_TOKEN" in env else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            v = json.load(r)["config"]["Version"]["Version"]
    except Exception as e:   # 403 (token without agent:read), unreachable, unexpected answer
        ctx.log(f"Nomad version not detected ({e}); using {NOMAD_IMAGE}. "
                'Grant agent { policy = "read" } to the deploy token, or pass image=.\n')
        return NOMAD_IMAGE
    m = re.match(r"\d+\.\d+\.\d+", str(v))   # "1.9.7+ent" → 1.9.7 (the public image has no +ent tags)
    if not m:
        ctx.log(f"Nomad version {v!r} not understood; using {NOMAD_IMAGE}\n")
        return NOMAD_IMAGE
    ctx.log(f"Nomad {v} on the cluster: using hashicorp/nomad:{m.group(0)}\n")
    return f"hashicorp/nomad:{m.group(0)}"


def _ca_bundle(ctx) -> str | None:
    """The agent's CA bundle copied into the workspace (the step container sees it there); None if it has none."""
    import ssl
    for path in (os.environ.get("SSL_CERT_FILE"), ssl.get_default_verify_paths().openssl_cafile,
                 "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt"):
        if path and os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                return ctx.write_secret_file("ca-certificates.crt", f.read())
    return None


def _nomad_job_id(path: str) -> str | None:
    import re
    try:
        m = re.search(r'^\s*job\s+"([^"]+)"', open(path, encoding="utf-8").read(), re.M)
    except OSError:
        return None
    return m.group(1) if m else None
