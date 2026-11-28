"""Validation and normalization of client input. Every function raises ValueError with a message for the UI."""
from __future__ import annotations

import re

from .settings import NAME_RE
from .store import one

MAX_STEPS = 100


def clean_ws(v) -> str:
    """Workspace must exist; empty means default."""
    w = str(v or "default").strip()
    if not one("SELECT 1 FROM workspaces WHERE name=?", (w,)):
        raise ValueError(f"Workspace {w!r} gibt es nicht")
    return w


def clean_folder(v) -> str:
    """Folder path ``team/backend``: segments like names, no empty ones, at most 5 levels."""
    parts = [x.strip() for x in str(v or "").strip("/").split("/") if x.strip()]
    if len(parts) > 5 or not all(NAME_RE.match(x) and x.strip(".") for x in parts):
        raise ValueError("Ordner: Segmente aus A-Z, 0-9, _.- getrennt durch /, höchstens 5 Ebenen")
    return "/".join(parts)


def clean_tags(v) -> list[str]:
    """Tags as a list or comma text; lower case, unique, at most 32 chars each, at most 20."""
    items = v if isinstance(v, list) else str(v or "").split(",")
    out = []
    for t in (str(x).strip().lower() for x in items):
        if t and t not in out:
            if not re.fullmatch(r"[a-z0-9_.:-]{1,32}", t):
                raise ValueError(f"Tag {t!r}: nur a-z, 0-9, _.:- (max. 32 Zeichen)")
            out.append(t)
    return out[:20]


def clean_params(v) -> dict[str, str]:
    return {str(k)[:64]: str(val)[:500] for k, val in (v or {}).items()}


def clean_meta(v) -> dict[str, str]:
    return {str(k): str(val)[:200] for k, val in (v or {}).items()}


def clean_steps(v) -> list[dict]:
    """Step list as reported by a runner, every step starts ``pending``."""
    return [{"name": s["name"], "needs": s.get("needs", []), "after": s.get("after", []), "image": s.get("image"),
             "status": "pending"} for s in (v or [])][:MAX_STEPS]
