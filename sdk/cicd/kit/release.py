"""Decision matrix: the path of a change (manual, button, dark deployment, continuous deployment)."""
from __future__ import annotations

from ..pipeline import StepFailed


PATHS = ("manual", "button", "dark", "cd")


def _truthy(v) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "y")


def route(ctx, stage: int | None = None, change: dict | None = None) -> str:
    """Decides the path to prod from the change's ticket fields (default: ``ctx.params``).

    Fields: issue_type, severity (cosmetic/minor/major/critical), points, warning (warning panel), gobd (GoBD path),
    flag (feature flag), risk (impact: low/high), tests ("green"/"red"). Stages as in the decision matrix:
    1 everything manual · 2 button for small changes · 3 + dark deployment behind a flag · 4 CD where green.
    A change without fields → manual (whatever isn't captured stays with a human). Stores the path in ``ctx.vars["route"]``."""
    c = {k: str(v).strip().lower() for k, v in (change if change is not None else ctx.params).items()}
    stage = int(stage or c.get("stage") or 2)
    why = []
    known = any(k in c for k in ("issue_type", "severity", "points"))
    try:
        points = float(c.get("points") or 99)
    except ValueError:
        points = 99
    small = c.get("severity") in ("cosmetic", "minor") or points <= 3
    warning, gobd, flag = _truthy(c.get("warning")), _truthy(c.get("gobd")), _truthy(c.get("flag"))
    green = c.get("tests", "green") in ("green", "ok", "success")
    high = c.get("risk") in ("high",)
    if not known:
        path, why = "manual", ["change not captured (no ticket fields)"]
    elif stage <= 1:
        path, why = "manual", ["stage 1: everything manual"]
    elif not green:
        path, why = "manual", ["tests not green"]
    elif stage >= 3 and flag and not warning:
        path, why = "dark", ["behind a feature flag: deploy switched off, flipping the flag is the release"]
    elif stage >= 4 and small and not (warning or gobd or high):
        path, why = "cd", ["small, no warning panel, no GoBD path, impact not high, tests green"]
    elif small and not (warning or gobd):
        path, why = "button", ["small (severity minor/cosmetic or ≤ 3 SP), no warning panel, no GoBD path, tests green"]
    elif stage >= 4:
        path = "button"
        why = [r for r, on in (("warning panel", warning), ("GoBD path", gobd), ("high impact", high),
                               ("not small", not small)) if on] or ["impact"]
    else:
        path = "manual"
        why = [r for r, on in (("warning panel", warning), ("GoBD path", gobd), ("not small", not small)) if on]
    ctx.vars["route"] = path
    ctx.reporter.emit("route", step=ctx.step, path=path, stage=stage)
    label = {"manual": "Manual", "button": "Button", "dark": "Dark deployment", "cd": "Continuous deployment"}[path]
    ctx.ui.badge("Route", label, tone={"cd": "ok", "dark": "info", "button": "warn", "manual": "info"}[path])
    ctx.ui.markdown(f"**Stage {stage} → {label}**\n\n" + "\n".join(f"- {w}" for w in why), label="Decision matrix")
    ctx.log(f"matrix (stage {stage}): {label} – {'; '.join(why)}")
    return path


def gate(ctx, what: str = "prod deploy") -> str:
    """Before the prod step: button waits for approval in the UI, CD/dark pass straight through.
    Manual should already skip the step via ``when=kit.not_manual``; if it gets here anyway, it fails."""
    path = ctx.vars.get("route", "manual")
    if path == "button":
        ctx.approve(f"Approve {what}?")
    elif path == "manual":
        raise StepFailed("route manual: waits for the bundled release")
    elif path == "dark":
        ctx.log("dark deployment: the feature stays switched off behind the flag")
    return path


def not_manual(ctx) -> bool:
    """For ``when=``: run the prod step only if the matrix doesn't say manual."""
    return ctx.vars.get("route", "manual") != "manual"
