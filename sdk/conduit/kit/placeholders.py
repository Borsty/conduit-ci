"""Fill placeholders in a workspace file from the properties of a configured cluster and/or a properties secret (e.g. a
Nomad job file whose ``{{PROPERTY_X}}`` an old Jenkins library replaced from a config file). The result may carry
secrets, so it goes to ``.conduit-secrets``."""
from __future__ import annotations

import os
import re

from ..pipeline import StepFailed

JENKINS = r"\{\{PROPERTY_(\w+)\}\}"   # deployAwsNomad of the Jenkins library: keys upper-cased
SECRET_KEYS = r"(?i)token|pass|secret|key|auth|credential"   # values of matching keys are masked in the log


def properties(text: str) -> dict[str, str]:
    """Java ``.properties``: ``key=value`` / ``key: value`` / ``key value``, ``#`` and ``!`` comments, lines ending in
    ``\\`` continue. Escapes other than the line continuation are not interpreted."""
    out, buf = {}, ""
    for raw in text.splitlines():
        line = raw.strip() if not buf else raw.lstrip()
        if not buf and (not line or line[0] in "#!"):
            continue
        if line.endswith("\\") and not line.endswith("\\\\"):
            buf += line[:-1]
            continue
        line, buf = buf + line, ""
        m = re.match(r"((?:[^=:\s\\]|\\.)+)\s*[=:\s]\s*(.*)$", line)
        k, v = (m.group(1), m.group(2)) if m else (line, "")
        out[k] = v
    return out


PLAIN = r"\{\{\s*([A-Za-z_][\w.-]*)\s*\}\}"   # {{key}}: clashes with Nomad template blocks, use only without them


def fill_placeholders(ctx, src: str, secret: str | None = None, pattern: str = JENKINS, dest: str | None = None,
                      ignore_case: bool = True, mask: str = SECRET_KEYS, cluster: str | None = None) -> str:
    """Reads ``src`` (relative to the workspace), replaces each match of ``pattern`` (group 1 = key) with that key's value
    and writes ``.conduit-secrets/<dest or basename>``. Values come from the properties of the configured ``cluster``
    (Deployments page, not secret) and from the properties secret ``secret`` (type *Config file*); with both, the
    secret wins on equal keys. At least one of the two is needed.
    Returns that relative path (usable in ``ctx.sh`` and e.g. ``kit.nomad_deploy``). A key the secret lacks fails
    the step, naming every missing key. ``ignore_case``: ``{{PROPERTY_NOMADURL}}`` matches ``nomadUrl``.
    ``mask``: regex on the key; those values are masked in all logs (the others, e.g. URLs, stay readable)."""
    if not secret and not cluster:
        raise StepFailed("fill_placeholders: give cluster= and/or secret=")
    props = dict(ctx.cluster(cluster).get("props") or {}) if cluster else {}
    if secret:
        sec = properties(ctx.secret(secret))
        for k, v in sec.items():
            if v and mask and re.search(mask, k):
                ctx.reporter.masks.append(v)
        props.update(sec)
    source = " + ".join(x for x in (cluster and f"cluster {cluster}", secret and f"secret {secret}") if x)
    look = {k.upper(): v for k, v in props.items()} if ignore_case else props
    try:
        with open(os.path.join(ctx.workspace, src), encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        raise StepFailed(f"fill_placeholders: {e}") from None
    rx = re.compile(pattern)
    missing, used = set(), set()

    def one(m):
        k = m.group(1).upper() if ignore_case else m.group(1)
        if k not in look:
            missing.add(m.group(1))
            return m.group(0)
        used.add(k)
        return look[k]
    text = rx.sub(one, text)
    if missing:
        raise StepFailed(f"fill_placeholders: {source} has no value for {', '.join(sorted(missing))}")
    ctx.log(f"{src}: {len(used)} placeholders filled from {source}")
    return ctx.write_secret_file(dest or os.path.basename(src), text)
