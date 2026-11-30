"""Deploy windows: refuse a step on certain weekdays (Jenkins: preventWeekendDeployment in jenkins-eros-library)."""
from __future__ import annotations

import datetime

from ..pipeline import StepFailed, param_true

WEEKEND = (4, 5, 6)   # Friday, Saturday, Sunday (datetime.weekday(): Monday = 0)


def _now(tz: str) -> tuple[datetime.datetime, str]:
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo(tz)), tz
    except Exception:   # no time zone data (image without tzdata): UTC, at most two hours off for Europe
        return datetime.datetime.now(datetime.timezone.utc), "UTC"


def weekend_gate(ctx, override: str = "weekend_override", days=WEEKEND, tz: str = "Europe/Berlin",
                 what: str = "Deployments to production") -> bool:
    """Fails the step on ``days`` (default Friday to Sunday, in ``tz``) unless the build parameter ``override`` is
    true; call it first in the prod step. Declare the parameter in the pipeline, e.g.
    ``p.param("weekend_override", type="bool", default="false")``; ``override=None``: no way around it.
    Returns True when the step may go on (an open day, or overridden: then with a warning badge)."""
    now, zone = _now(tz)
    if now.weekday() not in days:
        return True
    if override and param_true(ctx.params.get(override)):
        ctx.ui.badge("Weekend gate", f"overridden ({now:%A})", tone="warn")
        ctx.log(f"weekend gate: {now:%A} {now:%H:%M} {zone}, overridden by parameter {override}")
        return True
    hint = f"; parameter {override} overrides" if override else ""
    raise StepFailed(f"{what} are not allowed on a {now:%A} ({now:%H:%M} {zone}{hint})")
