"""Admins only: users, roles, audit log, the read-only configuration view and connection capacity."""
import time

from .. import accounts, audit, config, metrics
from ..settings import MAX_STREAMS, NAME_RE
from ..store import one, rows, write
from ..web import created, route


@route("GET", "/users", role="admin")
def list_users(req):
    return rows("SELECT name, role, sso, created, last_login FROM users ORDER BY sso, name")


@route("PUT", "/users/(?P<name>[^/]{1,200})", role="admin")
def save_user(req, name):
    """Create a local user (with password) or change role/password."""
    name, b = name[:68], req.body()
    cur = one("SELECT * FROM users WHERE name=?", (name,))
    role = accounts.check_role(b.get("role", cur["role"] if cur else "dev"))
    if cur and cur["role"] == "admin" and role != "admin" and accounts.admin_count() <= 1:
        raise ValueError("the last admin cannot be demoted")
    pw = b.get("password")
    if pw is not None:
        if name.startswith("sso:"):
            raise ValueError("password: at least 12 characters, local users only")
        pw = accounts.require_password(pw, "password: at least 12 characters, local users only")
    if not cur:
        if name.startswith("sso:") or not pw:
            raise ValueError("new local users need a password; SSO users are created on first login")
        if not NAME_RE.match(name):
            raise ValueError("Name: A-Z, 0-9, _.-")
        write("INSERT INTO users (name, pw, created, role, sso) VALUES (?,?,?,?,0)",
              (name, accounts.hash_pw(pw), time.time(), role))
        audit.log(req.name, "user.create", name, f"role={role}")
        return created({"name": name})
    write("UPDATE users SET role=? WHERE name=?", (role, name))
    if role != cur["role"]:
        audit.log(req.name, "user.role", name, f"{cur['role']} -> {role}")
    if pw is not None:
        audit.log(req.name, "user.password", name)
        accounts.set_password(name, pw)
        accounts.end_sessions_of(name, keep=req.name)   # end the other user's sessions


@route("DELETE", "/users/(?P<name>[^/]{1,200})", role="admin")
def delete_user(req, name):
    name = name[:68]
    if name == req.name:
        raise ValueError("you cannot delete yourself")
    if accounts.role_of(name) == "admin" and accounts.admin_count() <= 1:
        raise ValueError("the last admin cannot be deleted")
    write("DELETE FROM users WHERE name=?", (name,))
    write("DELETE FROM sessions WHERE user=?", (name,))
    write("DELETE FROM favs WHERE user=?", (name,))
    audit.log(req.name, "user.delete", name)


@route("GET", "/audit", role="admin")
def audit_log(req):
    return audit.recent(int(req.q.get("limit") or 200), int(req.q.get("before") or 0) or None, req.q.get("q", "")[:80])


@route("GET", "/config", role="admin")   # values come from YAML/env and are not editable in the UI
def show_config(req):
    return config.entries()


@route("GET", "/admin/capacity", role="admin")
def capacity(req):
    """Connection capacity (in memory since the server start): averages and peaks over 5 min, 1 h, 24 h."""
    return metrics.snapshot(MAX_STREAMS)
