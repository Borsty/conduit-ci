"""Container registry logins for ``ctx.docker_build`` / ``ctx.docker_push``: the credentials live in a Docker config
of their own under ``.conduit-secrets`` (removed when the run ends), never in the agent's ``~/.docker``."""
from __future__ import annotations

import hashlib
import os
import re
import shlex
import subprocess

from ..pipeline import StepFailed
from .images import AWS_CLI_IMAGE

_ECR = re.compile(r"^\d{12}\.dkr\.ecr(?:-fips)?\.([a-z0-9-]+)\.amazonaws\.com(?:\.cn)?$")


def ecr_login(ctx, registry: str, auth: dict | None = None, region: str | None = None,
              image: str = AWS_CLI_IMAGE) -> dict:
    """``aws ecr get-login-password`` + ``docker login`` for an ECR registry (``<account>.dkr.ecr.<region>.amazonaws.com``).

    ``auth``: AWS environment from ``kit.cloud_auth``, e.g. ``kit.cloud_auth(ctx, "aws-keys", secret="AWS_KEYS")``
    (static keys) or ``kit.cloud_auth(ctx, "aws", role_arn=…, image=kit.AWS_CLI_IMAGE)`` (OIDC; ``image`` so the
    token file path fits the CLI container). Without ``auth`` the CLI finds credentials itself (instance profile:
    only if the step containers reach the instance metadata service).
    Returns ``{"DOCKER_CONFIG": …}`` for ``ctx.docker_build(…, env=…)`` / ``ctx.docker_push(…, env=…)``."""
    m = _ECR.match(registry)
    region = region or (m.group(1) if m else None)
    if not region:
        raise StepFailed(f"ecr_login: {registry!r} is not an ECR registry host, pass region=")
    tag = hashlib.sha256(registry.encode()).hexdigest()[:10]
    pw_rel = ctx.write_secret_file(f"ecr-{tag}.pw", "")   # created by the agent, so it can read what the CLI wrote
    try:
        ctx.sh(f"aws ecr get-login-password --region {shlex.quote(region)} > {shlex.quote(ctx.path(pw_rel, image))}",
               env=auth, image=image)
        with open(os.path.join(ctx.workspace, pw_rel), encoding="utf-8") as f:
            pw = f.read().strip()
    finally:
        os.remove(os.path.join(ctx.workspace, pw_rel))
    if not pw:
        raise StepFailed("ecr_login: aws ecr get-login-password returned nothing")
    ctx.reporter.masks.append(pw)
    config = os.path.join(ctx.workspace, ".conduit-secrets", f"docker-{tag}")
    os.makedirs(config, mode=0o700, exist_ok=True)
    env = {"DOCKER_CONFIG": config}
    ctx.log(f"$ docker login --username AWS --password-stdin {registry}")
    r = subprocess.run(["docker", "login", "--username", "AWS", "--password-stdin", registry], input=pw, text=True,
                       capture_output=True, env={**os.environ, **env})
    if r.returncode:
        raise StepFailed(f"docker login {registry}: {r.stderr.strip() or r.stdout.strip()}")
    ctx.ui.badge("Registry", registry.split(".")[0] + " · ECR " + region, tone="info")
    return env
