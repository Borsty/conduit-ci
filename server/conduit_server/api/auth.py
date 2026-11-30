"""Login (password and OIDC), logout and the caller's own account."""
import hmac
import time

from .. import accounts, oidc, vault
from ..accounts import LoginThrottle
from ..store import one
from ..settings import BASE, SECURE_COOKIE, STATIC, VERSION
from ..web import Reply, redirect, route

throttle = LoginThrottle()
OIDC_COOKIE = "conduit_oidc"


STARTED = time.time()


@route("GET", "/health", public=True)
def health(req):
    """Liveness + readiness for Nomad/Docker checks: database answers, master key decrypts, UI is there. 503 if not."""
    checks = {}
    try:
        one("SELECT COUNT(*) FROM jobs")
        checks["database"] = "ok"
    except Exception as e:
        checks["database"] = type(e).__name__
    try:
        checks["master_key"] = "ok" if vault.decrypt("health", vault.encrypt("health", "x")) == "x" else "mismatch"
    except BaseException as e:   # master_key() exits on a broken key
        checks["master_key"] = type(e).__name__
    checks["ui"] = "ok" if (STATIC / "index.html").exists() else "missing"
    ok = all(v == "ok" for v in checks.values())
    body = {"ok": ok, "version": VERSION, "uptime": int(time.time() - STARTED), "checks": checks}
    return body if ok else Reply(503, body)


@route("GET", "/auth-info", public=True)
def auth_info(req):
    return {"oidc": oidc.ENABLED, "label": oidc.LABEL, "password": oidc.PASSWORD_LOGIN}


@route("POST", "/login", public=True)
def login(req):
    if not oidc.PASSWORD_LOGIN:
        return Reply(403, {"error": "password login disabled, use SSO"})
    ip = req.ip()
    if throttle.blocked(ip):
        return Reply(429, {"error": "too many failed attempts, try again later"})
    b = req.body()
    user, pw = str(b.get("user", "")), str(b.get("password", ""))
    if not accounts.authenticate(user, pw):
        throttle.failed(ip)
        time.sleep(0.5)
        return Reply(401, {"error": "wrong username or password"})
    throttle.succeeded(ip)
    accounts.touch_login(user)
    return Reply(200, {"user": user}, [("Set-Cookie", accounts.new_session(user))])


@route("POST", "/logout", public=True)
def logout(req):
    return Reply(204, None, [("Set-Cookie", accounts.end_session(req.cookie(accounts.SESSION_COOKIE)))])


def _public_base(req) -> str:
    if oidc.PUBLIC_URL:
        return oidc.PUBLIC_URL + BASE
    proto = req.headers.get("X-Forwarded-Proto") or ("https" if SECURE_COOKIE else "http")
    return f"{proto}://{req.headers.get('Host', 'localhost')}{BASE}"


if oidc.ENABLED:   # otherwise these paths fall through to 401 like any unknown route
    CLEAR_STATE = f"{OIDC_COOKIE}=; Path={BASE}/api/oidc/; Max-Age=0"

    @route("GET", "/oidc/login", public=True)
    def oidc_login(req):
        try:
            url, state = oidc.start(_public_base(req) + "/api/oidc/callback")
        except Exception as e:
            return Reply(502, {"error": f"SSO unreachable: {e}"})
        # Lax: the return from the IdP is a top-level navigation from a foreign site
        flags = f"Path={BASE}/api/oidc/; HttpOnly; SameSite=Lax; Max-Age={oidc.STATE_TTL}" + (
            "; Secure" if SECURE_COOKIE else "")
        return redirect(url, f"{OIDC_COOKIE}={state}; {flags}")

    @route("GET", "/oidc/callback", public=True)
    def oidc_callback(req):
        q, cookie = req.q, req.cookie(OIDC_COOKIE)
        state = q.get("state", "")
        if q.get("error"):
            return redirect(BASE + "/#sso=" + q["error"][:40], CLEAR_STATE)
        if not cookie or not hmac.compare_digest(cookie, state) or not q.get("code"):
            return redirect(BASE + "/#sso=state", CLEAR_STATE)
        try:
            user, groups = oidc.finish(state, q["code"])
        except ValueError as e:
            print(f"SSO rejected: {e}", flush=True)
            return redirect(BASE + "/#sso=denied", CLEAR_STATE)
        except Exception as e:
            print(f"SSO error: {e}", flush=True)
            return redirect(BASE + "/#sso=error", CLEAR_STATE)
        print(f"SSO-Login: {user}", flush=True)
        accounts.ensure_sso_user(user, groups)
        return redirect(BASE + "/", accounts.new_session(user), CLEAR_STATE)


@route("GET", "/whoami")
def whoami(req):
    return {"kind": req.kind, "name": req.name, "role": req.role, "version": VERSION}


@route("POST", "/me/password", role="viewer", by="user")   # every role may change its own password
def change_own_password(req):
    b = req.body()
    r = one("SELECT pw, sso FROM users WHERE name=?", (req.name,))
    if r["sso"]:
        raise ValueError("SSO accounts change their password at the identity provider")
    if not accounts.check_pw(str(b.get("old", "")), r["pw"]):
        raise ValueError("old password is wrong")
    accounts.set_password(req.name, accounts.require_password(b.get("new")))
