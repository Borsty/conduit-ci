"""Decision matrix: the path of a change (manual, button, dark deployment, continuous deployment)."""
from __future__ import annotations

from ..pipeline import StepFailed


PATHS = ("manuell", "knopfdruck", "dark", "cd")


def _truthy(v) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "ja", "y")


def route(ctx, stage: int | None = None, change: dict | None = None) -> str:
    """Bestimmt den Weg nach Prod aus den Ticket-Feldern des Changes (Standard: ``ctx.params``).

    Felder: issue_type, severity (cosmetic/minor/major/critical), points, warning (Warning-Panel), gobd (GoBD-Pfad),
    flag (Feature Flag), risk (Fallhöhe: niedrig/hoch), tests ("green"/"red"). Stufen wie in der Entscheidungsmatrix:
    1 alles Manuell · 2 Knopfdruck für Kleines · 3 + Dark Deployment hinter Flag · 4 CD, wo grün.
    Change ohne Felder → Manuell (nicht Erfasstes bleibt beim Menschen). Legt den Weg in ``ctx.vars["route"]`` ab."""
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
    green = c.get("tests", "green") in ("green", "grün", "ok", "success")
    high = c.get("risk") in ("hoch", "high")
    if not known:
        path, why = "manuell", ["Change nicht erfasst (keine Ticket-Felder)"]
    elif stage <= 1:
        path, why = "manuell", ["Stufe 1: alles Manuell"]
    elif not green:
        path, why = "manuell", ["Tests nicht grün"]
    elif stage >= 3 and flag and not warning:
        path, why = "dark", ["hinter Feature Flag: Deploy aus, Umschalten ist das Release"]
    elif stage >= 4 and small and not (warning or gobd or high):
        path, why = "cd", ["klein, kein Warning-Panel, kein GoBD-Pfad, Fallhöhe nicht hoch, Tests grün"]
    elif small and not (warning or gobd):
        path, why = "knopfdruck", ["klein (Severity minor/cosmetic oder ≤ 3 SP), kein Warning-Panel, kein GoBD-Pfad, Tests grün"]
    elif stage >= 4:
        path = "knopfdruck"
        why = [r for r, on in (("Warning-Panel", warning), ("GoBD-Pfad", gobd), ("Fallhöhe hoch", high),
                               ("nicht klein", not small)) if on] or ["Fallhöhe"]
    else:
        path = "manuell"
        why = [r for r, on in (("Warning-Panel", warning), ("GoBD-Pfad", gobd), ("nicht klein", not small)) if on]
    ctx.vars["route"] = path
    ctx.reporter.emit("route", step=ctx.step, path=path, stage=stage)
    label = {"manuell": "Manuell", "knopfdruck": "Knopfdruck", "dark": "Dark Deployment", "cd": "Continuous Deployment"}[path]
    ctx.ui.badge("Weg", label, tone={"cd": "ok", "dark": "info", "knopfdruck": "warn", "manuell": "info"}[path])
    ctx.ui.markdown(f"**Stufe {stage} → {label}**\n\n" + "\n".join(f"- {w}" for w in why), label="Entscheidungsmatrix")
    ctx.log(f"Matrix (Stufe {stage}): {label} – {'; '.join(why)}")
    return path


def gate(ctx, what: str = "Prod-Deploy") -> str:
    """Vor dem Prod-Schritt: Knopfdruck wartet auf Freigabe in der UI, CD/Dark laufen durch.
    Manuell sollte den Step schon per ``when=kit.not_manual`` überspringen; kommt er trotzdem, schlägt er fehl."""
    path = ctx.vars.get("route", "manuell")
    if path == "knopfdruck":
        ctx.approve(f"{what} freigeben?")
    elif path == "manuell":
        raise StepFailed("Weg Manuell: wartet auf das Sammel-Release")
    elif path == "dark":
        ctx.log("Dark Deployment: Feature bleibt hinter dem Flag aus")
    return path


def not_manual(ctx) -> bool:
    """Für ``when=``: Prod-Step nur, wenn die Matrix nicht Manuell ergibt."""
    return ctx.vars.get("route", "manuell") != "manuell"
