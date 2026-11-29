"""Terraform (IaC): init → plan → (approval) → apply of exactly the reviewed plan, with cloud credentials per phase.

    env = kit.terraform(ctx, "infra/network",
                        auth={"provider": "aws", "role_arn": "arn:aws:iam::123456789012:role/tf-plan", "region": "eu-central-1"},
                        apply_auth={"provider": "aws", "role_arn": "arn:aws:iam::123456789012:role/tf-apply",
                                    "region": "eu-central-1", "environment": "prod"},
                        vars={"env": "prod"}, workspace="prod")

``auth`` is used for init/plan, ``apply_auth`` (default: ``auth``) for apply, *after* the approval, so it may carry
an ``environment`` (the OIDC ``sub`` then ends in ``:environment:prod``, which only an approved step gets).
A read-only plan role and a write apply role is the usual split. Options of ``auth``: see ``kit.cloud``.

The plan file stays in the workspace (it can hold secret values): it is not uploaded. The run view gets a summary
table (``terraform show -json``) and a progress panel from the log; outputs (non-sensitive) are returned.
"""
from __future__ import annotations

import contextlib
import json
import os
import shlex

from ..pipeline import StepFailed
from .cloud import cloud_auth
from .images import TERRAFORM_IMAGE

ACTIONS = {("create",): "create", ("update",): "update", ("delete",): "destroy", ("delete", "create"): "replace",
           ("create", "delete"): "replace", ("read",): "read"}


def terraform(ctx, dir: str = ".", auth: dict | None = None, apply_auth: dict | None = None, env: dict | None = None,
              vars: dict | None = None, var_files: tuple | list = (), backend_config: dict | None = None,
              workspace: str | None = None, approve: bool | str = True, plan_only: bool = False, destroy: bool = False,
              image: str = TERRAFORM_IMAGE) -> dict:
    """Returns {"changes": {"create": n, ...}, "applied": bool, "outputs": {...}}."""
    tf = f"terraform -chdir={shlex.quote(dir)}"
    base = {"TF_IN_AUTOMATION": "1", "TF_INPUT": "0", **(env or {})}
    plan_env = {**base, **(_auth(ctx, auth, image))}

    init = [f"{tf} init -input=false -no-color"]
    init += [f"-backend-config={shlex.quote(f'{k}={v}')}" for k, v in (backend_config or {}).items()]
    ctx.sh(" ".join(init), env=plan_env, image=image)
    if workspace:
        ctx.sh(f"{tf} workspace select -or-create -no-color {shlex.quote(workspace)}", env=plan_env, image=image)

    args = [f"-var-file={shlex.quote(f)}" for f in var_files]
    args += [f"-var {shlex.quote(f'{k}={v}')}" for k, v in (vars or {}).items()]
    try:
        rc = ctx.sh(f"{tf} plan -input=false -no-color -detailed-exitcode -out=tfplan {'-destroy ' if destroy else ''}"
                    + " ".join(args), env=plan_env, check=False, image=image)
        if rc not in (0, 2):
            raise StepFailed(f"terraform plan: Exit-Code {rc}")
        changes = _summary(ctx, tf, dir, plan_env, image)
        res = {"changes": changes, "applied": False, "outputs": {}}
        if rc == 0:
            ctx.ui.badge("Terraform", "no changes", tone="ok")
            return res
        text = ", ".join(f"{n} to {k}" for k, n in changes.items() if n and k != "read") or "changes"
        if plan_only:
            ctx.ui.badge("Terraform", f"plan: {text}", tone="info")
            return res
        if approve:
            ctx.approve(approve if isinstance(approve, str) else f"Terraform apply in {dir}{f' ({workspace})' if workspace else ''}: {text}")
        apply_env = {**base, **_auth(ctx, apply_auth, image)} if apply_auth else plan_env
        ctx.sh(f"{tf} apply -input=false -no-color tfplan", env=apply_env, image=image)
        res["applied"] = True
        res["outputs"] = _outputs(ctx, tf, dir, apply_env, image)
        ctx.ui.badge("Terraform", f"applied: {text}", tone="ok")
        return res
    finally:   # the plan file can hold secrets in clear text: never leave it in the workspace
        with contextlib.suppress(FileNotFoundError):
            os.remove(os.path.join(ctx.workspace, dir, "tfplan"))


def _auth(ctx, spec: dict | None, image) -> dict:
    if not spec:
        return {}
    spec = dict(spec)
    return cloud_auth(ctx, spec.pop("provider"), image=image, **spec)


def _json(ctx, cmd, dir, name, env, image):
    rel = os.path.join(dir, ".conduit-" + name)
    ctx.sh(f"{cmd} > {shlex.quote(rel)}", env=env, image=image)   # redirect: relative to the workspace, not -chdir
    path = os.path.join(ctx.workspace, rel)
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    finally:
        os.remove(path)


def _summary(ctx, tf, dir, env, image) -> dict:
    """Plan as a table in the run view; returns counts per action."""
    plan = _json(ctx, f"{tf} show -json tfplan", dir, "plan.json", env, image)
    counts, rows = {"create": 0, "update": 0, "replace": 0, "destroy": 0}, []
    for rc in plan.get("resource_changes") or []:
        act = ACTIONS.get(tuple(rc.get("change", {}).get("actions") or ()), None)
        if not act or act == "read":
            continue
        counts[act] += 1
        if len(rows) < 200:
            rows.append({"Action": act, "Resource": rc.get("address", "?")})
    if rows:
        ctx.ui.table("Terraform plan", rows)
    return counts


def _outputs(ctx, tf, dir, env, image) -> dict:
    out = _json(ctx, f"{tf} output -json", dir, "outputs.json", env, image)
    vals = {k: v.get("value") for k, v in out.items() if not v.get("sensitive")}
    if vals:
        ctx.ui.table("Terraform outputs", [{"Output": k, "Value": json.dumps(v)[:300]} for k, v in vals.items()])
    return vals
