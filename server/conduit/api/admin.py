"""Admins only: users, roles and the read-only configuration view."""
import time

from .. import accounts, config
from ..settings import NAME_RE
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
        raise ValueError("Der letzte Admin kann nicht herabgestuft werden")
    pw = b.get("password")
    if pw is not None:
        if name.startswith("sso:"):
            raise ValueError("Passwort: mindestens 12 Zeichen, nur für lokale Nutzer")
        pw = accounts.require_password(pw, "Passwort: mindestens 12 Zeichen, nur für lokale Nutzer")
    if not cur:
        if name.startswith("sso:") or not pw:
            raise ValueError("Neue lokale Nutzer brauchen ein Passwort; SSO-Nutzer entstehen beim ersten Login")
        if not NAME_RE.match(name):
            raise ValueError("Name: A-Z, 0-9, _.-")
        write("INSERT INTO users (name, pw, created, role, sso) VALUES (?,?,?,?,0)",
              (name, accounts.hash_pw(pw), time.time(), role))
        return created({"name": name})
    write("UPDATE users SET role=? WHERE name=?", (role, name))
    if pw is not None:
        accounts.set_password(name, pw)
        accounts.end_sessions_of(name, keep=req.name)   # end the other user's sessions


@route("DELETE", "/users/(?P<name>[^/]{1,200})", role="admin")
def delete_user(req, name):
    name = name[:68]
    if name == req.name:
        raise ValueError("Sich selbst löschen geht nicht")
    if accounts.role_of(name) == "admin" and accounts.admin_count() <= 1:
        raise ValueError("Der letzte Admin kann nicht gelöscht werden")
    write("DELETE FROM users WHERE name=?", (name,))
    write("DELETE FROM sessions WHERE user=?", (name,))


@route("GET", "/config", role="admin")   # values come from YAML/env and are not editable in the UI
def show_config(req):
    return config.entries()
