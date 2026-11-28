"""Apidog API tests via the Apidog CLI, or a FAKE mode with plain HTTP checks (``fake_apidog.py``)."""
from __future__ import annotations

import os
import shlex

from ..pipeline import StepFailed
from .build import junit
from .fake import use_fake
from .images import NODE_IMAGE, PYTHON_IMAGE


def apidog(ctx, scenario: str | None = None, folder: str | None = None, environment: str | None = None,
           env_vars: dict | None = None, token_secret: str = "APIDOG_ACCESS_TOKEN", out: str = "reports/apidog",
           image: str = NODE_IMAGE, extra: str = "", check: bool = True, fake: bool | str = False,
           cases: str = "apidog/cases.json") -> dict:
    """Apidog-CLI (``npx apidog-cli run``) gegen einen Service; ``env_vars`` z. B. {"baseUrl": "http://app:8080"}.

    ``scenario`` = Testszenario-ID (-t), ``folder`` = Ordner-ID (-f), ``environment`` = Umgebungs-ID (-e).
    Ergebnis: JUnit-Bericht in ``out``, ausgewertet als Widgets.
    ``fake=True`` (oder ``"auto"`` und kein Token-Secret): statt der Apidog-CLI echte HTTP-Prüfungen aus ``cases``
    (JSON im Repo, siehe ``fake_apidog.py``) gegen ``env_vars["baseUrl"]``, gleiche JUnit-Auswertung."""
    if use_fake(ctx, fake, token_secret):
        return _fake_apidog(ctx, cases, (env_vars or {}).get("baseUrl", ""), out, check)
    if not (scenario or folder):
        raise StepFailed("apidog: scenario oder folder angeben")
    parts = ["npx -y apidog-cli@latest run --access-token \"$APIDOG_ACCESS_TOKEN\""]
    parts.append(f"-t {shlex.quote(scenario)}" if scenario else f"-f {shlex.quote(folder)}")
    if environment:
        parts.append(f"-e {shlex.quote(environment)}")
    for k, v in (env_vars or {}).items():
        parts.append(f"--env-var {shlex.quote(f'{k}={v}')}")
    parts += ["-r cli,junit", f"--out-dir {shlex.quote(out)}", extra]
    rc = ctx.sh(" ".join(p for p in parts if p), env={"APIDOG_ACCESS_TOKEN": ctx.secret(token_secret)},
                check=False, image=image)
    res = junit(ctx, f"{out}/**/*.xml", "Apidog")
    if rc and check:
        raise StepFailed(f"Apidog: Exit-Code {rc}")
    return res


def _fake_apidog(ctx, cases, base_url, out, check) -> dict:
    """Kopiert fake_apidog.py in den Workspace und führt es im Python-Image im Run-Netz aus (erreicht ``http://app:8080``)."""
    ctx.ui.badge("Apidog", "FAKE: eigene HTTP-Prüfungen statt Apidog-CLI", tone="warn")
    dst = os.path.join(ctx.workspace, ".cicd", "fake_apidog.py")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(os.path.join(os.path.dirname(__file__), "fake_apidog.py"), encoding="utf-8") as src, open(dst, "w") as f:
        f.write(src.read())
    rc = ctx.sh(f"python .cicd/fake_apidog.py {shlex.quote(cases)} {shlex.quote(base_url)} {shlex.quote(out)}",
                check=False, image=PYTHON_IMAGE)
    res = junit(ctx, f"{out}/**/*.xml", "Apidog (FAKE)")
    if rc and check:
        raise StepFailed(f"Apidog (FAKE): Exit-Code {rc}")
    return res
