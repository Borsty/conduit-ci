"""Nomad deploys (``nomad job run``) with deployment reporting for the Deployments page."""
from __future__ import annotations

import os
import shlex

from ..pipeline import StepFailed
from .images import NOMAD_IMAGE


def nomad_deploy(ctx, jobfile: str, vars: dict | None = None, addr_secret: str = "NOMAD_ADDR",
                 token_secret: str | None = "NOMAD_TOKEN", image: str = NOMAD_IMAGE, plan_only: bool = False,
                 cluster: str = "default", job: str | None = None, namespace: str | None = None):
    """``nomad job plan`` + ``nomad job run`` mit ``-var``. Adresse und Token kommen aus Secrets.

    ``cluster``: Name für die Seite „Deployments“ (pro Cluster eigene Secrets, z. B. ``addr_secret="NOMAD_ADDR_PROD"``).
    ``job``: Nomad-Job-ID, Standard: aus ``job "…"`` in der Datei. Das deployte Image ist ``vars["image"]``, falls gesetzt."""
    env = {"NOMAD_ADDR": ctx.secret(addr_secret)}
    if token_secret:   # None: Cluster ohne ACLs (Nomad lehnt sonst jeden Nicht-UUID-Token ab)
        env["NOMAD_TOKEN"] = ctx.secret(token_secret)
    if namespace:
        env["NOMAD_NAMESPACE"] = namespace
    var_args = " ".join(f"-var {shlex.quote(f'{k}={v}')}" for k, v in (vars or {}).items())
    job_id = job or _nomad_job_id(os.path.join(ctx.workspace, jobfile))
    job = shlex.quote(jobfile)
    # plan: Exit 0 = keine Änderung, 1 = Änderungen, 255 = Fehler
    rc = ctx.sh(f"nomad job plan {var_args} {job}", env=env, check=False, image=image)
    if rc not in (0, 1):
        raise StepFailed(f"nomad job plan: Exit-Code {rc}")
    if plan_only:
        ctx.ui.badge("Nomad", "nur Plan", tone="info")
        return
    # vor dem Run melden: `nomad job run` wartet auf das Ende des Rollouts, die Seite „Deployments“ soll ihn schon live zeigen
    ctx.deployed(job_id or os.path.basename(jobfile).split(".")[0], cluster=cluster, image=(vars or {}).get("image"),
                 namespace=namespace or "default", addr_secret=addr_secret, token_secret=token_secret or "")
    ctx.sh(f"nomad job run {var_args} {job}", env=env, image=image)
    ctx.ui.badge("Nomad", os.path.basename(jobfile) + " deployt", tone="ok")
    if env["NOMAD_ADDR"].startswith("http"):
        ctx.ui.link("Nomad-UI", env["NOMAD_ADDR"].rstrip("/") + "/ui/jobs")


def _nomad_job_id(path: str) -> str | None:
    import re
    try:
        m = re.search(r'^\s*job\s+"([^"]+)"', open(path, encoding="utf-8").read(), re.M)
    except OSError:
        return None
    return m.group(1) if m else None
