"""Optionaler OIDC-Login (z. B. Keycloak): Authorization Code Flow mit PKCE, nur stdlib.

Aktiv, wenn CICD_OIDC_ISSUER und CICD_OIDC_CLIENT_ID gesetzt sind:
  CICD_OIDC_ISSUER          z. B. https://sso.example.de/realms/home
  CICD_OIDC_CLIENT_ID       Client in Keycloak (confidential oder public)
  CICD_OIDC_CLIENT_SECRET_FILE / CICD_OIDC_CLIENT_SECRET   Client-Secret (Datei bevorzugt; bei public weglassen)
  CICD_OIDC_ALLOWED         optional: kommagetrennte Gruppen/Rollen, eine davon muss der Nutzer haben
                            (Claims groups, realm_access.roles, resource_access.<client>.roles)
  CICD_OIDC_LABEL           Text des Buttons (Standard "Keycloak")
  CICD_PUBLIC_URL           öffentliche Basis-URL ohne BASE, z. B. https://sjandt.de (sonst aus Host/X-Forwarded-Proto)
  CICD_OIDC_PASSWORD_LOGIN=0  lokalen Passwort-Login abschalten

Das ID-Token kommt direkt per TLS vom Token-Endpunkt; laut OIDC Core 3.1.3.7 darf der Client dann
auf die Signaturprüfung verzichten. Geprüft werden iss, aud/azp, exp und nonce.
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

ISSUER = os.environ.get("CICD_OIDC_ISSUER", "").rstrip("/")
CLIENT_ID = os.environ.get("CICD_OIDC_CLIENT_ID", "")
LABEL = os.environ.get("CICD_OIDC_LABEL", "Keycloak")
ALLOWED = {x.strip() for x in os.environ.get("CICD_OIDC_ALLOWED", "").split(",") if x.strip()}
PUBLIC_URL = os.environ.get("CICD_PUBLIC_URL", "").rstrip("/")
PASSWORD_LOGIN = os.environ.get("CICD_OIDC_PASSWORD_LOGIN", "1") != "0" or not (ISSUER and CLIENT_ID)
ENABLED = bool(ISSUER and CLIENT_ID)
STATE_TTL = 600

_meta: dict | None = None
_pending: dict[str, dict] = {}     # state -> {verifier, nonce, redirect, t}
_lock = threading.Lock()


def client_secret() -> str:
    f = os.environ.get("CICD_OIDC_CLIENT_SECRET_FILE")
    if f:
        return Path(f).read_text().strip()
    return os.environ.get("CICD_OIDC_CLIENT_SECRET", "")


def _get_json(url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers={"Accept": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read()[:300].decode(errors="replace")
        raise RuntimeError(f"OIDC {e.code} von {urllib.parse.urlparse(url).netloc}: {body}") from None


def meta() -> dict:
    global _meta
    if _meta is None:
        m = _get_json(ISSUER + "/.well-known/openid-configuration")
        if m.get("issuer", "").rstrip("/") != ISSUER:
            raise RuntimeError(f"OIDC: Issuer passt nicht ({m.get('issuer')})")
        _meta = m
    return _meta


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def start(redirect_uri: str) -> tuple[str, str]:
    """Liefert (URL zum IdP, state). state kommt zusätzlich in ein Cookie (Bindung an den Browser)."""
    state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    now = time.time()
    with _lock:
        for k in [k for k, v in _pending.items() if now - v["t"] > STATE_TTL]:
            del _pending[k]
        if len(_pending) > 1000:
            raise RuntimeError("zu viele offene Anmeldungen")
        _pending[state] = {"verifier": verifier, "nonce": nonce, "redirect": redirect_uri, "t": now}
    q = urllib.parse.urlencode({
        "response_type": "code", "client_id": CLIENT_ID, "redirect_uri": redirect_uri, "scope": "openid profile email",
        "state": state, "nonce": nonce, "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()),
        "code_challenge_method": "S256"})
    return meta()["authorization_endpoint"] + "?" + q, state


def _roles(claims: dict) -> set:
    out = set(claims.get("groups") or [])
    out |= {g.lstrip("/") for g in out}                     # Keycloak-Gruppen kommen als "/admins"
    out |= set((claims.get("realm_access") or {}).get("roles") or [])
    for c in (claims.get("resource_access") or {}).values():
        out |= set(c.get("roles") or [])
    return out


def finish(state: str, code: str) -> str:
    """Tauscht den Code, prüft das ID-Token, gibt den Benutzernamen zurück (ValueError bei Ablehnung)."""
    with _lock:
        p = _pending.pop(state, None)
    if not p or time.time() - p["t"] > STATE_TTL:
        raise ValueError("Anmeldung abgelaufen, bitte erneut")
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": p["redirect"],
            "client_id": CLIENT_ID, "code_verifier": p["verifier"]}
    sec = client_secret()
    if sec:
        form["client_secret"] = sec
    tok = _get_json(meta()["token_endpoint"], urllib.parse.urlencode(form).encode(),
                    {"Content-Type": "application/x-www-form-urlencoded"})
    idt = tok.get("id_token")
    if not idt:
        raise ValueError("kein ID-Token")
    seg = idt.split(".")[1]
    c = json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)))
    aud = c.get("aud") if isinstance(c.get("aud"), list) else [c.get("aud")]
    if c.get("iss", "").rstrip("/") != ISSUER or CLIENT_ID not in aud or c.get("exp", 0) < time.time() \
            or c.get("nonce") != p["nonce"] or (len(aud) > 1 and c.get("azp") != CLIENT_ID):
        raise ValueError("ID-Token ungültig")
    roles = _roles(c)
    if ALLOWED and not (ALLOWED & roles):
        raise ValueError("kein Zugriff (Gruppe/Rolle fehlt)")
    user = str(c.get("preferred_username") or c.get("email") or c["sub"])[:64]
    return "sso:" + user
