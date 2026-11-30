"""Users, passwords (scrypt), browser sessions, API tokens, the monitor key and roles."""
from __future__ import annotations

import hashlib
import json
import re
import hmac
import secrets
import time

from .settings import AGENT_TOKEN_FILE, BASE, MIN_PASSWORD, NAME_RE, ROLES, SECURE_COOKIE, SESSION_TTL, SSO_DEFAULT_ROLE
from .store import db, one, transaction, write
from .vault import write_private

SESSION_COOKIE = "conduit_session"
LOGIN_WINDOW, LOGIN_MAX_FAILS = 600, 10


# ---------- passwords ----------
def hash_pw(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${h.hex()}"


def check_pw(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
        return hmac.compare_digest(hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex(), h)
    except Exception:
        return False


def require_password(pw, msg="password: at least 12 characters") -> str:
    if len(str(pw or "")) < MIN_PASSWORD:
        raise ValueError(msg)
    return str(pw)


def require_name(name: str, msg="Name: A-Z, 0-9, _.-") -> str:
    if not NAME_RE.match(name):
        raise ValueError(msg)
    return name


class LoginThrottle:
    """At most LOGIN_MAX_FAILS failed logins per IP in LOGIN_WINDOW seconds (in memory)."""

    def __init__(self):
        self._fails: dict[str, list[float]] = {}

    def blocked(self, ip: str) -> bool:
        now = time.time()
        self._fails[ip] = [t for t in self._fails.get(ip, []) if now - t < LOGIN_WINDOW]
        return len(self._fails[ip]) >= LOGIN_MAX_FAILS

    def failed(self, ip: str):
        self._fails.setdefault(ip, []).append(time.time())

    def succeeded(self, ip: str):
        self._fails.pop(ip, None)


# ---------- users and roles ----------
def role_of(user: str) -> str | None:
    r = one("SELECT role FROM users WHERE name=?", (user,))
    return r["role"] if r and r["role"] in ROLES else None


def admin_count() -> int:
    return one("SELECT COUNT(*) FROM users WHERE role='admin'")[0]


def check_role(role) -> str:
    if role not in ROLES:
        raise ValueError("role: admin, dev or viewer")
    return role


def authenticate(user: str, pw: str) -> bool:
    r = one("SELECT pw FROM users WHERE name=?", (user,))
    return bool(r and check_pw(pw, r["pw"]) and role_of(user))


def touch_login(user: str):
    write("UPDATE users SET last_login=? WHERE name=?", (time.time(), user))


def save_local_user(name: str, pw: str, role: str):
    """Create or reset (CLI ``adduser``)."""
    write("INSERT INTO users (name, pw, created, role, sso) VALUES (?,?,?,?,0) ON CONFLICT(name) DO UPDATE "
          "SET pw=excluded.pw, role=excluded.role", (name, hash_pw(pw), time.time(), role))


def ensure_sso_user(name: str, groups=()):
    """SSO accounts are created on first login with ``oidc.default_role``; an admin changes the role later.
    Their groups/roles from the ID token are refreshed on every login (workspace approvers: ``group:…``)."""
    write("INSERT INTO users (name, pw, created, role, sso, groups) VALUES (?, '', ?, ?, 1, ?) "
          "ON CONFLICT(name) DO UPDATE SET groups=excluded.groups",
          (name, time.time(), SSO_DEFAULT_ROLE, json.dumps(list(groups))))
    touch_login(name)


def set_password(name: str, pw: str):
    write("UPDATE users SET pw=? WHERE name=?", (hash_pw(pw), name))


# ---------- sessions ----------
def session_cookie(value: str, max_age: int) -> str:
    return f"{SESSION_COOKIE}={value}; Path={BASE}/; HttpOnly; SameSite=Strict; Max-Age={max_age}" + (
        "; Secure" if SECURE_COOKIE else "")


def new_session(user: str) -> str:
    """Creates a session and returns the Set-Cookie value."""
    now, sid = time.time(), secrets.token_urlsafe(32)
    with transaction() as c:
        c.execute("DELETE FROM sessions WHERE expires<?", (now,))
        c.execute("INSERT INTO sessions VALUES (?,?,?)", (sid, user, now + SESSION_TTL))
    return session_cookie(sid, SESSION_TTL)


def session_user(sid: str | None) -> str | None:
    if not sid:
        return None
    r = one("SELECT user, expires FROM sessions WHERE id=?", (sid,))
    return r["user"] if r and r["expires"] > time.time() else None


def end_session(sid: str | None) -> str:
    if sid:
        write("DELETE FROM sessions WHERE id=?", (sid,))
    return f"{SESSION_COOKIE}=; Path={BASE}/; Max-Age=0"


def end_sessions_of(user: str, keep: str | None = None):
    write("DELETE FROM sessions WHERE user=? AND user!=?", (user, keep or ""))


# ---------- API tokens and the monitor key ----------
def token_hash(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


def clean_scope(v) -> str:
    """Secret scope of a token: comma-separated name globs (``NOMAD_*,DOCKER_TOKEN``), ``*`` = all, ``-`` = none."""
    globs = [g.strip() for g in str(v if v is not None else "*").split(",") if g.strip()]
    if not globs or not all(re.fullmatch(r"[A-Za-z0-9_*?-]{1,64}", g) for g in globs):
        raise ValueError("secrets: comma-separated names or globs like NOMAD_*, * for all, - for none")
    return ",".join(globs)[:500]


def clean_trigger(v) -> str:
    """Pipelines a token may start: comma-separated job name globs (``app-*,release``), ``*`` = all, ``-`` = none."""
    globs = [g.strip() for g in str(v if v is not None else "-").split(",") if g.strip()]
    if not globs or not all(re.fullmatch(r"[A-Za-z0-9_.*?-]{1,64}", g) for g in globs):
        raise ValueError("trigger: comma-separated pipeline names or globs like app-*, * for all, - for none")
    return ",".join(globs)[:500]


def new_token(name: str, scope: str = "*", trigger: str = "-") -> str:
    t = "conduit_" + secrets.token_urlsafe(32)
    write("INSERT INTO tokens (hash,name,created,last_used,secrets,trigger) VALUES (?,?,?,NULL,?,?)",
          (token_hash(t), name, time.time(), clean_scope(scope), clean_trigger(trigger)))
    return t


def token_info(raw: str) -> tuple[str, str, str] | None:
    """(name, secret scope, trigger scope) of an API token, or None."""
    h = token_hash(raw)
    r = one("SELECT name, secrets, trigger FROM tokens WHERE hash=?", (h,))
    if not r:
        return None
    write("UPDATE tokens SET last_used=? WHERE hash=?", (time.time(), h))
    return r["name"], r["secrets"] or "*", r["trigger"] or "-"


def token_name(raw: str) -> str | None:
    info = token_info(raw)
    return info[0] if info else None


def scope_allows(scope: str, secret: str) -> bool:
    import fnmatch
    return any(g != "-" and fnmatch.fnmatchcase(secret, g) for g in (scope or "*").split(","))


def bootstrap_agent_token():
    """Docker Compose: on first start create an agent token and write it to $CONDUIT_AGENT_TOKEN_FILE
    (volume shared with the agent container). Nothing happens if the file exists."""
    from pathlib import Path
    if not AGENT_TOKEN_FILE or Path(AGENT_TOKEN_FILE).exists():
        return
    write_private(AGENT_TOKEN_FILE, new_token("agent-docker") + "\n")
    print(f"agent token created: {AGENT_TOKEN_FILE} (name agent-docker)", flush=True)


def new_monitor_key() -> str:
    """Read access to /api/monitor only (wall screens). A new key replaces the old one."""
    key = "mon_" + secrets.token_urlsafe(24)
    write("INSERT INTO settings VALUES ('monitor_key', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (token_hash(key),))
    return key


def monitor_key_ok(key: str) -> bool:
    r = one("SELECT v FROM settings WHERE k='monitor_key'")
    return bool(key and r and hmac.compare_digest(token_hash(key), r["v"]))
