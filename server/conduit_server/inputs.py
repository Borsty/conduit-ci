"""Validation and normalization of client input. Every function raises ValueError with a message for the UI."""
from __future__ import annotations

import re

from .settings import NAME_RE
from .store import default_hidden, one, visible_workspaces

MAX_STEPS = 100


def clean_ws(v) -> str:
    """Workspace must exist; empty means default (or the first configured one when default is hidden)."""
    w = str(v or "").strip() or (visible_workspaces()[0]["name"] if default_hidden() else "default")
    if not one("SELECT 1 FROM workspaces WHERE name=?", (w,)):
        raise ValueError(f"workspace {w!r} does not exist")
    return w


def clean_secret_name(v) -> str:
    """Name of a secret (or empty), e.g. the Git credentials of a job."""
    v = str(v or "").strip()
    if v and not re.fullmatch(r"[A-Za-z0-9_]{1,64}", v):
        raise ValueError("secret name: A-Z, 0-9, _ (max. 64)")
    return v


def clean_branches(v) -> str:
    """Multibranch filter: a regex the whole branch name must match (empty = single branch)."""
    v = str(v or "").strip()[:200]
    if v:
        try:
            re.compile(v)
        except re.error as e:
            raise ValueError(f"branch filter: bad regex ({e})") from None
    return v


def branch_ok(job, branch: str) -> bool:
    """May a run of this job build ``branch``? Multibranch: matches the filter; else only the job's branch."""
    if not branch or len(branch) > 200 or branch.startswith("-") or ".." in branch or any(c in branch for c in " ~^:?*[\\"):
        return False
    return bool(re.fullmatch(job["branches"], branch)) if job["branches"] else branch == job["ref"]


def clean_folder(v) -> str:
    """Folder path ``team/backend``: segments like names, no empty ones, at most 5 levels."""
    parts = [x.strip() for x in str(v or "").strip("/").split("/") if x.strip()]
    if len(parts) > 5 or not all(NAME_RE.match(x) and x.strip(".") for x in parts):
        raise ValueError("folder: segments of A-Z, 0-9, _.- separated by /, at most 5 levels")
    return "/".join(parts)


def clean_tags(v) -> list[str]:
    """Tags as a list or comma text; lower case, unique, at most 32 chars each, at most 20."""
    items = v if isinstance(v, list) else str(v or "").split(",")
    out = []
    for t in (str(x).strip().lower() for x in items):
        if t and t not in out:
            if not re.fullmatch(r"[a-z0-9_.:-]{1,32}", t):
                raise ValueError(f"Tag {t!r}: only a-z, 0-9, _.:- (max. 32 characters)")
            out.append(t)
    return out[:20]


def clean_params(v) -> dict[str, str]:
    return {str(k)[:64]: str(val)[:500] for k, val in (v or {}).items()}


def clean_meta(v) -> dict[str, str]:
    return {str(k): str(val)[:200] for k, val in (v or {}).items()}


def clean_steps(v) -> list[dict]:
    """Step list as reported by a runner, every step starts ``pending``."""
    return [{"name": s["name"], "needs": s.get("needs", []), "after": s.get("after", []), "image": s.get("image"),
             "title": str(s.get("title") or "")[:80], "description": str(s.get("description") or "")[:200],
             "when": str(s.get("when") or "")[:200], "status": "pending"} for s in (v or [])][:MAX_STEPS]
