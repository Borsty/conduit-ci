"""SQLite storage: one connection per thread, writes serialized by one lock, readers woken after every commit."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager

from .settings import DATA

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (name TEXT PRIMARY KEY, pw TEXT NOT NULL, created REAL);
CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, user TEXT, expires REAL);
CREATE TABLE IF NOT EXISTS tokens (hash TEXT PRIMARY KEY, name TEXT, created REAL, last_used REAL);
CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, name TEXT UNIQUE, repo TEXT, ref TEXT, file TEXT, created REAL);
CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, job TEXT, pipeline TEXT, status TEXT, source TEXT,
  steps TEXT, meta TEXT, created REAL, started REAL, finished REAL, agent TEXT, number INTEGER);
CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT, t REAL, kind TEXT, step TEXT, data TEXT);
CREATE INDEX IF NOT EXISTS events_run ON events(run, seq);
CREATE TABLE IF NOT EXISTS secrets (name TEXT PRIMARY KEY, value TEXT, updated REAL, updated_by TEXT);
CREATE TABLE IF NOT EXISTS secret_uses (secret TEXT, pipeline TEXT, last REAL, run TEXT, n INTEGER, PRIMARY KEY (secret, pipeline));
CREATE TABLE IF NOT EXISTS monitor (pipeline TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS favs (user TEXT, kind TEXT, key TEXT, created REAL, PRIMARY KEY (user, kind, key));
CREATE TABLE IF NOT EXISTS job_branches (job TEXT, branch TEXT, sha TEXT, PRIMARY KEY (job, branch));
CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS artifacts (id INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT, pipeline TEXT, number INTEGER,
  step TEXT, kind TEXT, name TEXT, digest TEXT, t REAL);
CREATE TABLE IF NOT EXISTS deployments (id INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT, pipeline TEXT, number INTEGER,
  step TEXT, cluster TEXT, namespace TEXT, job TEXT, image TEXT, t REAL);
CREATE TABLE IF NOT EXISTS clusters (name TEXT PRIMARY KEY, addr_secret TEXT, token_secret TEXT,
  status TEXT, reported REAL, reporter TEXT);
CREATE TABLE IF NOT EXISTS workspaces (name TEXT PRIMARY KEY, title TEXT, created REAL);
CREATE TABLE IF NOT EXISTS approvals (run TEXT, step TEXT, status TEXT, message TEXT, asked REAL, decided REAL, by TEXT,
  PRIMARY KEY (run, step));
CREATE TABLE IF NOT EXISTS hook_deliveries (id TEXT PRIMARY KEY, t REAL);
CREATE TABLE IF NOT EXISTS audit (seq INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, who TEXT, action TEXT, target TEXT,
  detail TEXT);
CREATE INDEX IF NOT EXISTS audit_t ON audit(t);
CREATE INDEX IF NOT EXISTS artifacts_run ON artifacts(run);
CREATE TABLE IF NOT EXISTS tests (id INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT, pipeline TEXT, number INTEGER,
  step TEXT, label TEXT, total INTEGER, passed INTEGER, failed INTEGER, errors INTEGER, skipped INTEGER, time REAL,
  cases TEXT, t REAL);
CREATE INDEX IF NOT EXISTS tests_run ON tests(run);
CREATE INDEX IF NOT EXISTS tests_pipeline ON tests(pipeline, number);
"""

# Columns added after the first release: (table, column, type). Existing users stay admin (roles since 2026-11-28).
MIGRATIONS = [
    ("workspaces", "approvers", "TEXT"),      # JSON list: user names, role:<r>, group:<g>; empty = any non-viewer
    ("workspaces", "auto_approve", "INTEGER"),  # 1/0; NULL = allowed unless the workspace has approvers
    ("jobs", "promote_from", "TEXT"),         # unused (promotion removed 2026-11-30); kept so existing DBs migrate unchanged
    ("users", "groups", "TEXT"),              # JSON list of SSO groups/roles (last login)
    ("jobs", "params", "TEXT"),   # build parameter definitions (params.py), JSON list
    ("jobs", "pipe_params", "TEXT"),   # definitions declared in the pipeline file, as the agent last reported them
    ("deployments", "verify", "TEXT"),   # NULL: run finished normally; pending/verified/failed/unverified: agent lost
    ("deployments", "verify_note", "TEXT"),
    ("runs", "seen", "REAL"),   # last sign of life from the agent working on the run
    ("runs", "cancel_req", "TEXT"),   # who asked to abort a running run
    ("jobs", "folder", "TEXT DEFAULT ''"),
    ("jobs", "tags", "TEXT DEFAULT '[]'"),
    ("jobs", "workspace", "TEXT DEFAULT 'default'"),
    ("runs", "workspace", "TEXT DEFAULT 'default'"),
    ("clusters", "workspace", "TEXT DEFAULT 'default'"),
    ("clusters", "props", "TEXT DEFAULT '{}'"),   # non-secret key=value of the deploy target (placeholders, -var)
    ("users", "role", "TEXT DEFAULT 'admin'"),
    ("users", "sso", "INTEGER DEFAULT 0"),
    ("users", "last_login", "REAL"),
    ("jobs", "poll", "INTEGER DEFAULT 0"),
    ("jobs", "polled_sha", "TEXT"),
    ("jobs", "hook", "TEXT"),                    # encrypted webhook secret, NULL = no webhook
    ("jobs", "labels", "TEXT DEFAULT '[]'"),     # agent labels a run of this job needs
    ("jobs", "max_parallel", "INTEGER"),         # runs of this job at once (NULL/0 = no limit)
    ("jobs", "git_secret", "TEXT DEFAULT ''"),
    ("jobs", "branches", "TEXT DEFAULT ''"),     # multibranch: regex of the branches to build (empty = only ref)
    ("secrets", "type", "TEXT DEFAULT ''"),      # '' text, key (SSH private key), token, login (username:password), file (config file)
    ("tokens", "secrets", "TEXT DEFAULT '*'"),
    ("tokens", "trigger", "TEXT DEFAULT '-'"),   # pipelines the token may start: comma-separated name globs, - = none
    ("runs", "attempt", "INTEGER DEFAULT 1"),
    ("artifacts", "size", "INTEGER"),            # kind 'file': uploaded files (kind 'image': built images)
    ("artifacts", "sha", "TEXT"),                # SHA-256 = name of the stored object
    ("artifacts", "copied", "TEXT"),             # run the file was uploaded in (re-runs take files over)
]

_local = threading.local()
_lock = threading.Lock()
_changed = threading.Condition()
_generation = 0


def _migrate_name():
    """Databases created before the rename were called cicd.db; take them over once."""
    old, new = DATA / "cicd.db", DATA / "conduit.db"
    if old.exists() and not new.exists():
        old.rename(new)  # atomic; no lock: db() runs while callers hold _lock


def db() -> sqlite3.Connection:
    c = getattr(_local, "c", None)
    if c is None:
        DATA.mkdir(parents=True, exist_ok=True)
        _migrate_name()
        c = sqlite3.connect(DATA / "conduit.db", timeout=10)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=DELETE")  # WAL is unreliable on NFS/FUSE
        _local.c = c
    return c


def one(sql, args=()):
    return db().execute(sql, args).fetchone()


def rows(sql, args=()) -> list[dict]:
    return [dict(r) for r in db().execute(sql, args)]


def commit():
    global _generation
    db().commit()
    with _changed:
        _generation += 1
        _changed.notify_all()


@contextmanager
def transaction():
    """Several writes under the lock, committed together."""
    with _lock:
        try:
            yield db()
        except BaseException:
            db().rollback()   # never leave the write lock behind for other threads
            raise
        commit()


def write(sql, args=()):
    with transaction() as c:
        return c.execute(sql, args)


def wait_for_change(seen: int, timeout: float) -> tuple[bool, int]:
    """Block until a commit newer than ``seen`` (or the timeout). Returns (changed, current generation)."""
    with _changed:
        if seen == _generation:
            _changed.wait(timeout)
        return seen != _generation, _generation


WS_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def configured_workspaces() -> dict | None:
    """The ``workspaces`` config: {name: {"title", "approvers", "auto_approve"}}, or None when not set.
    Env CONDUIT_WORKSPACES is "name=Title,..." or JSON (what the YAML turns into)."""
    raw = os.environ.get("CONDUIT_WORKSPACES", "").strip()
    if not raw:
        return None
    if raw.startswith("{"):
        items = json.loads(raw).items()
    else:
        items = [(n.strip(), t) for n, _, t in (p.strip().partition("=") for p in raw.split(",")) if n.strip()]
    want = {}
    for name, v in items:
        if not WS_NAME.match(name):
            raise SystemExit(f"workspaces: invalid name {name!r} (a-z, 0-9, _-, max. 32)")
        v = v if isinstance(v, dict) else {"title": v}
        unknown = set(v) - {"title", "approvers", "auto_approve"}
        if unknown:
            raise SystemExit(f"workspaces.{name}: unknown key(s) {', '.join(sorted(unknown))} (title, approvers, auto_approve)")
        ap = v.get("approvers") or []
        ap = [a.strip() for a in (ap.split(",") if isinstance(ap, str) else ap) if str(a).strip()]
        aa = v.get("auto_approve")
        want[name] = {"title": str(v.get("title") or name).strip()[:80] or name, "approvers": [str(a)[:100] for a in ap][:50],
                      "auto_approve": None if aa is None else int(str(aa).lower() in ("1", "true", "yes", "on"))}
    return want


def _sync_workspaces(c):
    """Workspaces come from the config (``workspaces``); unset = keep the DB.
    Listed ones are created or updated; unlisted ones are dropped when empty, kept (with a warning) when they still
    have pipelines, clusters or secrets. ``default`` always exists (hidden when the config leaves it out)."""
    want = configured_workspaces()
    if want is None:
        return
    for name, w in want.items():
        c.execute("INSERT INTO workspaces (name, title, created, approvers, auto_approve) VALUES (?,?,?,?,?) "
                  "ON CONFLICT(name) DO UPDATE SET title=excluded.title, approvers=excluded.approvers, "
                  "auto_approve=excluded.auto_approve",
                  (name, w["title"], time.time(), json.dumps(w["approvers"]), w["auto_approve"]))
    if "default" not in want and (c.execute("SELECT 1 FROM jobs WHERE workspace='default'").fetchone()
                                  or c.execute("SELECT 1 FROM clusters WHERE workspace='default'").fetchone()):
        print("WARNING: workspace 'default' is not in the config but still has pipelines or clusters; shown until "
              "they are moved", file=sys.stderr)
    for (name,) in c.execute("SELECT name FROM workspaces").fetchall():
        if name in want or name == "default":
            continue
        used = (c.execute("SELECT 1 FROM jobs WHERE workspace=?", (name,)).fetchone()
                or c.execute("SELECT 1 FROM clusters WHERE workspace=?", (name,)).fetchone()
                or c.execute("SELECT 1 FROM secrets WHERE name LIKE ?", (name + "/%",)).fetchone())
        if used:
            print(f"WARNING: workspace {name!r} is not in the config but still has pipelines, clusters or secrets; kept",
                  file=sys.stderr)
        else:
            c.execute("DELETE FROM workspaces WHERE name=?", (name,))


def init_db():
    with transaction() as c:
        c.executescript(SCHEMA)
        for table, col, typ in MIGRATIONS:
            if col not in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        c.execute("INSERT OR IGNORE INTO workspaces (name, title, created) VALUES ('default', 'Default', ?)", (time.time(),))
        _sync_workspaces(c)
        # build monitor: drop flags of pipelines that no longer exist (no job, no runs), e.g. deleted before this was handled
        n = c.execute("DELETE FROM monitor WHERE pipeline NOT IN (SELECT name FROM jobs) "
                      "AND pipeline NOT IN (SELECT DISTINCT pipeline FROM runs)").rowcount
        if n:
            print(f"[conduit] build monitor: removed {n} entr{'y' if n == 1 else 'ies'} of deleted pipelines", flush=True)


def default_hidden() -> bool:
    """``default`` is hidden when the config lists workspaces without it and it holds no pipelines or clusters."""
    names = configured_workspaces() or {}
    return bool(names) and "default" not in names and not (
        one("SELECT 1 FROM jobs WHERE workspace='default'") or one("SELECT 1 FROM clusters WHERE workspace='default'"))


def visible_workspaces():
    """Workspaces for lists and the switcher, ``default`` first unless hidden."""
    hide = default_hidden()
    return [w for w in db().execute("SELECT * FROM workspaces ORDER BY name='default' DESC, name")
            if not (hide and w["name"] == "default")]


def run_row(r) -> dict:
    d = dict(r)
    d["steps"] = json.loads(d["steps"] or "[]")
    d["meta"] = json.loads(d["meta"] or "{}")
    # display only: a running run that waits for a human (ctx.approve); its status stays "running"
    d["waiting"] = d.get("status") == "running" and any(s.get("status") == "waiting" for s in d["steps"])
    return d


def get_run(rid: str) -> dict:
    r = one("SELECT * FROM runs WHERE id=?", (rid,))
    if not r:
        raise KeyError(rid)
    return run_row(r)
