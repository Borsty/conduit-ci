"""Audit log: who read or changed which secret, token or user. No IP addresses (privacy), no values.

Kept for ``CONDUIT_AUDIT_DAYS`` days (default 180); older entries are dropped at most once an hour while logging.
"""
from __future__ import annotations

import os
import sys
import time

from .store import rows, write

DAYS = float(os.environ.get("CONDUIT_AUDIT_DAYS", 180) or 180)
_purged = [0.0]


def log(who: str | None, action: str, target: str, detail: str = ""):
    """Never raises: a full disk must not turn a secret read into an error for the agent."""
    now = time.time()
    try:
        write("INSERT INTO audit (t, who, action, target, detail) VALUES (?,?,?,?,?)",
              (now, str(who or "?")[:80], action[:40], str(target)[:200], str(detail)[:300]))
        if now - _purged[0] > 3600:
            _purged[0] = now
            write("DELETE FROM audit WHERE t < ?", (now - DAYS * 86400,))
    except Exception as e:
        print(f"audit: {e}", file=sys.stderr, flush=True)


def recent(limit: int = 200, before: int | None = None, q: str = "") -> list[dict]:
    conds, args = [], []
    if before:
        conds.append("seq < ?"); args.append(before)
    if q:
        conds.append("(who LIKE ? OR action LIKE ? OR target LIKE ?)"); args += [f"%{q}%"] * 3
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    return rows(f"SELECT * FROM audit{where} ORDER BY seq DESC LIMIT ?", (*args, min(int(limit), 500)))
