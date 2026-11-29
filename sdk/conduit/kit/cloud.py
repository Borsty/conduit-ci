"""Cloud credentials for a step, one provider per function, chosen by name: ``kit.cloud_auth(ctx, "aws", ...)``
returns the environment variables to pass to ``ctx.sh(..., env=...)`` (or ``kit.terraform(..., env=...)``).

Providers
  ``aws``       OIDC web identity federation: the server signs a short-lived token for this step
                (``ctx.id_token``), the AWS SDK/CLI/Terraform trade it for role credentials
                (AssumeRoleWithWebIdentity). No AWS keys in Conduit. Setup: docs/cloud-auth.md.
  ``aws-keys``  static access keys from a username/password secret (``KEY_ID:SECRET``), fallback without OIDC.

New providers (``gcp``, ``azure``) are a function ``(ctx, image, **options) -> env`` in ``PROVIDERS``.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading

from ..pipeline import StepFailed

REFRESH = 300   # s: the token file is rewritten this often while the step runs (SDKs re-read it to refresh)


def cloud_auth(ctx, provider: str, *, image: str | None = None, **options) -> dict:
    """Environment for the given provider; ``image`` = image of the commands that use it (for file paths)."""
    fn = PROVIDERS.get(provider)
    if not fn:
        raise StepFailed(f"cloud_auth: unknown provider {provider!r} (known: {', '.join(PROVIDERS)})")
    return fn(ctx, image, **options)


def _claims(token: str) -> dict:
    p = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))


def _refresh(ctx, name: str, body: dict, every: float):
    """Background: new token into the same file until the server refuses (step or run over)."""
    c, rid, stop = ctx.run.client, ctx.run.server_run, threading.Event()

    def loop():
        while not stop.wait(every) and os.path.exists(os.path.join(ctx.workspace, ".conduit-secrets", name)):
            try:
                t = c.post(f"/api/runs/{rid}/id-token", body)["token"]
            except Exception:   # step finished (403) or server away: the current token stays until it expires
                return
            ctx.reporter.masks.append(t)
            ctx.write_secret_file(name, t)
    threading.Thread(target=loop, daemon=True, name=f"oidc-refresh-{name}").start()
    return stop


def aws(ctx, image, role_arn: str, region: str | None = None, environment: str | None = None,
        audience: str = "sts.amazonaws.com", session_name: str | None = None, ttl: int | None = None) -> dict:
    """AWS via OIDC: ``role_arn`` must trust Conduit's issuer (IAM OIDC provider) with a ``sub`` condition."""
    if not re.fullmatch(r"arn:aws[a-z-]*:iam::\d{12}:role/[\w+=,.@/-]{1,512}", role_arn or ""):
        raise StepFailed(f"aws: role_arn {role_arn!r} is not an IAM role ARN")
    token = ctx.id_token(audience, environment, ttl)
    c = _claims(token)
    name = "aws-web-identity-" + hashlib.sha256(f"{role_arn}|{environment}".encode()).hexdigest()[:10]
    rel = ctx.write_secret_file(name, token)
    body = {"step": ctx.step, "audience": audience, **({"environment": environment} if environment else {}),
            **({"ttl": ttl} if ttl else {})}
    _refresh(ctx, name, body, min(REFRESH, max(30, (c["exp"] - c["iat"]) / 2)))
    session = re.sub(r"[^\w+=,.@-]", "-", session_name or f"conduit-{c['pipeline']}-{c['run_number']}")[:64]
    env = {"AWS_ROLE_ARN": role_arn, "AWS_WEB_IDENTITY_TOKEN_FILE": ctx.path(rel, image),
           "AWS_ROLE_SESSION_NAME": session, "AWS_STS_REGIONAL_ENDPOINTS": "regional"}
    if region:
        env["AWS_REGION"] = env["AWS_DEFAULT_REGION"] = region
    ctx.log(f"AWS: role {role_arn} via OIDC (sub {c['sub']}, session {session})")
    ctx.ui.badge("AWS", role_arn.split("/")[-1] + (f" · {environment}" if environment else ""), tone="info")
    return env


def aws_keys(ctx, image, secret: str = "AWS_KEYS", region: str | None = None) -> dict:
    """Static keys: a username/password secret holding ``ACCESS_KEY_ID:SECRET_ACCESS_KEY``."""
    key_id, key = ctx.login(secret)
    env = {"AWS_ACCESS_KEY_ID": key_id, "AWS_SECRET_ACCESS_KEY": key}
    if region:
        env["AWS_REGION"] = env["AWS_DEFAULT_REGION"] = region
    ctx.ui.badge("AWS", f"static keys ({secret})", tone="warn")
    return env


PROVIDERS = {"aws": aws, "aws-keys": aws_keys}
