"""Apidog API tests via the Apidog CLI, or a FAKE mode with plain HTTP checks (``fake_apidog.py``)."""
from __future__ import annotations

import os
import re
import shlex

from ..pipeline import StepFailed
from .build import junit
from .fake import use_fake
from .images import NODE_IMAGE, PYTHON_IMAGE


TARGETS = {"scenario": "-t", "folder": "-f", "suite": "--test-suite", "case": "--test-case"}


def apidog(ctx, scenario: str | None = None, folder: str | None = None, environment: str | None = None,
           env_vars: dict | None = None, token_secret: str = "APIDOG_ACCESS_TOKEN", out: str = "reports/apidog",
           image: str = NODE_IMAGE, extra: str = "", check: bool = True, fake: bool | str = False,
           cases: str = "apidog/cases.json", *, suite: str | None = None, case: str | None = None,
           collection: str | None = None, project: str | None = None, branch: str | None = None,
           base_url: str | None = None, base_url_var: str = "baseUrl", global_vars: dict | None = None,
           secret_vars: dict | None = None, variables: str | None = None, iterations: int | None = None,
           iteration_data: str | None = None, on_error: str | None = None, timeout: int | None = None,
           insecure: bool = False, ca_cert: str | None = None, upload_report: bool | str = False, html: bool = False,
           version: str = "2", api_base_url: str | None = None, carry_runtime_variables: bool = False) -> dict:
    """Apidog API tests with the Apidog CLI (``apidog run``), result as JUnit widgets. Full guide: docs/apidog.md.

    What to run, exactly one of:
      ``scenario`` (-t) | ``folder`` (-f, all scenarios in a folder) | ``suite`` (--test-suite) | ``case`` (--test-case)
      IDs from the Apidog app, need the access token (secret ``token_secret``), optionally ``project`` and
      ``branch`` (sprint branch name) | ``collection``: an exported ``*.apidog-cli.json`` in the repo (no token).
    Where: ``environment`` (Apidog environment ID) and/or ``base_url`` (sets the variable ``base_url_var``,
      default ``baseUrl``; the requests or the environment must use ``{{baseUrl}}``).
    Account region: ``api_base_url``, e.g. ``"https://api.eu.apidog.com"`` for EU accounts (a token of an EU account
      is rejected by the default host).
    Variables: ``env_vars`` (--env-var), ``global_vars`` (--global-var), ``secret_vars`` {"apiKey": "SECRET_NAME"}
      (environment variables from Conduit secrets, never in the command line), ``variables`` (a JSON file).
    Run: ``iterations``, ``iteration_data`` (CSV/JSON file or test data ID), ``on_error`` (ignore|continue|end),
      ``timeout`` (ms per request), ``insecure``, ``ca_cert`` (PEM file), ``upload_report`` (``True``: overview to the
      Apidog cloud, or the CLI's value, e.g. ``"detail"``; the report URL becomes a link in the run view),
      ``carry_runtime_variables`` (variables set by one scenario reach the next in a suite/folder run),
      ``html`` (HTML report kept as run artifact), ``extra`` (more CLI options), ``version`` (apidog-cli npm version).
    ``fake=True`` (or ``"auto"`` without the token secret): own HTTP checks from ``cases`` instead (fake_apidog.py)."""
    env_vars = dict(env_vars or {})
    if base_url:
        env_vars[base_url_var] = base_url
    if not collection and use_fake(ctx, fake, token_secret):   # a collection needs no token
        return _fake_apidog(ctx, cases, env_vars.get(base_url_var, ""), out, check)
    picked = {k: v for k, v in {"scenario": scenario, "folder": folder, "suite": suite, "case": case,
                                "collection": collection}.items() if v}
    if len(picked) != 1:
        raise StepFailed("apidog: pass exactly one of scenario, folder, suite, case or collection"
                         + (f" (got {', '.join(picked)})" if picked else ""))
    if on_error not in (None, "ignore", "continue", "end"):
        raise StepFailed("apidog: on_error must be ignore, continue or end")
    q = shlex.quote
    parts = [f"npx -y apidog-cli@{q(version)} run"]
    env = {}
    if collection:
        parts.append(q(collection))
    else:
        parts.append('--access-token "$APIDOG_ACCESS_TOKEN"')
        env["APIDOG_ACCESS_TOKEN"] = ctx.secret(token_secret).strip()   # a pasted token often ends in a newline
        k, v = next(iter(picked.items()))
        parts.append(f"{TARGETS[k]} {q(str(v))}")
        if project:
            parts.append(f"--project {q(str(project))}")
        if branch:
            parts.append(f"--branch {q(str(branch))}")
    if environment:
        parts.append(f"-e {q(str(environment))}")
    parts += [f"--env-var {q(f'{k}={v}')}" for k, v in env_vars.items()]
    parts += [f"--global-var {q(f'{k}={v}')}" for k, v in (global_vars or {}).items()]
    for i, (k, sec) in enumerate((secret_vars or {}).items()):   # value only in the environment, masked in the log
        env[f"APIDOG_SV{i}"] = ctx.secret(sec)
        parts.append(f'--env-var {q(k)}="$APIDOG_SV{i}"')
    if variables:
        parts.append(f"--variables {q(variables)}")
    if iterations:
        parts.append(f"-n {int(iterations)}")
    if iteration_data:
        parts.append(f"-d {q(str(iteration_data))}")
    if on_error:
        parts.append(f"--on-error {on_error}")
    if timeout:
        parts.append(f"--timeout-request {int(timeout)}")
    if insecure:
        parts.append("-k")
    if ca_cert:
        parts.append(f"--ssl-extra-ca-certs {q(ca_cert)}")
    if upload_report:
        parts.append("--upload-report" + ("" if upload_report is True else f" {q(str(upload_report))}"))
    if carry_runtime_variables:
        parts.append("--carry-runtime-variables")
    if api_base_url:
        parts.append(f"--api-base-url {q(api_base_url)}")
    parts += [f"-r cli,junit{',html' if html else ''}", f"--out-dir {q(out)}", extra]
    log = f"{out}/apidog-run.log"   # the cloud report URL is only printed, so the output is kept for it
    rc = ctx.sh(f"set -o pipefail; mkdir -p {q(out)}; " + " ".join(p for p in parts if p) + f" 2>&1 | tee {q(log)}",
                env=env, check=False, image=image)
    res = junit(ctx, f"{out}/**/*.xml", "Apidog")
    try:
        with open(os.path.join(ctx.workspace, log), encoding="utf-8", errors="replace") as f:
            url = re.search(r"https://\S*api-test/test-report/\d+", f.read())
        if url:
            ctx.ui.link("Apidog report", url.group(0))
    except OSError:
        pass
    if html:
        ctx.upload(f"{out}/**/*.html", required=False)
    if rc and check:
        raise StepFailed(f"Apidog: Exit-Code {rc}")
    return res


def _fake_apidog(ctx, cases, base_url, out, check) -> dict:
    """Copies fake_apidog.py into the workspace and runs it in the Python image in the run network (reaches ``http://app:8080``)."""
    ctx.ui.badge("Apidog", "FAKE: own HTTP checks instead of the Apidog CLI", tone="warn")
    dst = os.path.join(ctx.workspace, ".conduit", "fake_apidog.py")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(os.path.join(os.path.dirname(__file__), "fake_apidog.py"), encoding="utf-8") as src, open(dst, "w") as f:
        f.write(src.read())
    rc = ctx.sh(f"python .conduit/fake_apidog.py {shlex.quote(cases)} {shlex.quote(base_url)} {shlex.quote(out)}",
                check=False, image=PYTHON_IMAGE)
    res = junit(ctx, f"{out}/**/*.xml", "Apidog (FAKE)")
    if rc and check:
        raise StepFailed(f"Apidog (FAKE): Exit-Code {rc}")
    return res
