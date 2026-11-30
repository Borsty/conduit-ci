"""Optional OIDC login (e.g. Keycloak): authorization code flow with PKCE, stdlib only.

Active when CONDUIT_OIDC_ISSUER and CONDUIT_OIDC_CLIENT_ID are set:
  CONDUIT_OIDC_ISSUER          z. B. https://sso.example.de/realms/home
  CONDUIT_OIDC_CLIENT_ID       client in Keycloak (confidential or public)
  CONDUIT_OIDC_CLIENT_SECRET_FILE / CONDUIT_OIDC_CLIENT_SECRET   client secret (file preferred; omit for public)
  CONDUIT_OIDC_ALLOWED         optional: comma-separated groups/roles, the user must have one of them
                            (Claims groups, realm_access.roles, resource_access.<client>.roles)
  CONDUIT_OIDC_LABEL           button text (default "Keycloak")
  CONDUIT_PUBLIC_URL           public base URL without BASE, e.g. https://example.com (otherwise from Host/X-Forwarded-Proto)
  CONDUIT_OIDC_PASSWORD_LOGIN=0  disable the local password login

The ID token comes straight from the token endpoint over TLS; per OIDC Core 3.1.3.7 the client may then
skip the signature check. iss, aud/azp, exp and nonce are checked.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ISSUER = os.environ.get("CONDUIT_OIDC_ISSUER", "").rstrip("/")
CLIENT_ID = os.environ.get("CONDUIT_OIDC_CLIENT_ID", "")
LABEL = os.environ.get("CONDUIT_OIDC_LABEL", "Keycloak")
ALLOWED = {x.strip() for x in os.environ.get("CONDUIT_OIDC_ALLOWED", "").split(",") if x.strip()}
PUBLIC_URL = os.environ.get("CONDUIT_PUBLIC_URL", "").rstrip("/")
PASSWORD_LOGIN = os.environ.get("CONDUIT_OIDC_PASSWORD_LOGIN", "1") != "0" or not (ISSUER and CLIENT_ID)
ENABLED = bool(ISSUER and CLIENT_ID)
STATE_TTL = 600

_meta: dict | None = None
_pending: dict[str, dict] = {}     # state -> {verifier, nonce, redirect, t}
_lock = threading.Lock()


def client_secret() -> str:
    f = os.environ.get("CONDUIT_OIDC_CLIENT_SECRET_FILE")
    if f:
        return Path(f).read_text().strip()
    return os.environ.get("CONDUIT_OIDC_CLIENT_SECRET", "")


def _get_json(url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers={"Accept": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read()[:300].decode(errors="replace")
        raise RuntimeError(f"OIDC {e.code} from {urllib.parse.urlparse(url).netloc}: {body}") from None


def meta() -> dict:
    global _meta
    if _meta is None:
        m = _get_json(ISSUER + "/.well-known/openid-configuration")
        if m.get("issuer", "").rstrip("/") != ISSUER:
            raise RuntimeError(f"OIDC: issuer mismatch ({m.get('issuer')})")
        _meta = m
    return _meta


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def start(redirect_uri: str) -> tuple[str, str]:
    """Returns (URL to the IdP, state). state also goes into a cookie (binding to the browser)."""
    state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    now = time.time()
    with _lock:
        for k in [k for k, v in _pending.items() if now - v["t"] > STATE_TTL]:
            del _pending[k]
        if len(_pending) > 1000:
            raise RuntimeError("too many pending sign-ins")
        _pending[state] = {"verifier": verifier, "nonce": nonce, "redirect": redirect_uri, "t": now}
    q = urllib.parse.urlencode({
        "response_type": "code", "client_id": CLIENT_ID, "redirect_uri": redirect_uri, "scope": "openid profile email",
        "state": state, "nonce": nonce, "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()),
        "code_challenge_method": "S256"})
    return meta()["authorization_endpoint"] + "?" + q, state


def _roles(claims: dict) -> set:
    out = set(claims.get("groups") or [])
    out |= {g.lstrip("/") for g in out}                     # Keycloak groups arrive as "/admins"
    out |= set((claims.get("realm_access") or {}).get("roles") or [])
    for c in (claims.get("resource_access") or {}).values():
        out |= set(c.get("roles") or [])
    return out


def finish(state: str, code: str) -> tuple[str, list[str]]:
    """Exchanges the code, checks the ID token, returns the username (ValueError when rejected)."""
    with _lock:
        p = _pending.pop(state, None)
    if not p or time.time() - p["t"] > STATE_TTL:
        raise ValueError("sign-in expired, please try again")
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": p["redirect"],
            "client_id": CLIENT_ID, "code_verifier": p["verifier"]}
    sec = client_secret()
    if sec:
        form["client_secret"] = sec
    tok = _get_json(meta()["token_endpoint"], urllib.parse.urlencode(form).encode(),
                    {"Content-Type": "application/x-www-form-urlencoded"})
    idt = tok.get("id_token")
    if not idt:
        raise ValueError("no ID token")
    seg = idt.split(".")[1]
    c = json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)))
    aud = c.get("aud") if isinstance(c.get("aud"), list) else [c.get("aud")]
    if c.get("iss", "").rstrip("/") != ISSUER or CLIENT_ID not in aud or c.get("exp", 0) < time.time() \
            or c.get("nonce") != p["nonce"] or (len(aud) > 1 and c.get("azp") != CLIENT_ID):
        raise ValueError("ID token invalid")
    roles = _roles(c)
    if ALLOWED and not (ALLOWED & roles):
        raise ValueError("no access (group/role missing)")
    user = str(c.get("preferred_username") or c.get("email") or c["sub"])[:64]
    return "sso:" + user, sorted(roles)[:100]   # groups/roles: workspace approvers may name them (group:…)
