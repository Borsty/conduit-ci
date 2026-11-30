"""Conduit as an OpenID Connect identity provider for pipeline steps ("OIDC for CI", like Bitbucket Pipelines or
GitHub Actions): a step asks for a short-lived signed JWT and trades it at a cloud for temporary credentials, e.g.
AWS ``AssumeRoleWithWebIdentity``. No cloud keys are stored in Conduit.

Issuer   ``$CONDUIT_PUBLIC_URL$CONDUIT_BASE/api/idp`` (CONDUIT_PUBLIC_URL is required: the cloud must reach it)
Public   ``<issuer>/.well-known/openid-configuration`` and ``<issuer>/jwks`` (no login)
Token    ``POST /api/runs/<run>/id-token`` with the agent token of the run: {"step", "audience", "environment"?, "ttl"?}

Who gets a token: only the agent that claimed the run (not a local ``--report`` runner, which could claim any
branch), only while the run and the step are running. ``environment`` (e.g. "prod") goes into ``sub`` only when a
human approved this step (``ctx.approve``), so a cloud role can require ``...:environment:prod``.

``sub`` = ``workspace:<ws>:pipeline:<pipeline>:ref:<branch>[:environment:<env>]``; more claims (run, step, sha,
triggered_by, approved_by) for audit and for clouds that can match them.

Keys: RSA-2048, RS256, encrypted with the master key in the ``settings`` table (``idp_keys``), created on first
use. ``server.py idp-rotate`` adds a new signing key and keeps the previous one in the JWKS (tokens live ≤ 1 h).
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import threading
import time

from . import vault
from .settings import BASE
from .store import one, write

PUBLIC_URL = os.environ.get("CONDUIT_PUBLIC_URL", "").rstrip("/")
ISSUER = f"{PUBLIC_URL}{BASE}/api/idp" if PUBLIC_URL else ""
TTL_DEFAULT, TTL_MAX = 900, 3600
ENV_RX = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_lock = threading.Lock()
_cache: dict = {}   # kid -> private key object


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _load() -> list[dict]:
    r = one("SELECT v FROM settings WHERE k='idp_keys'")
    return json.loads(r["v"]) if r else []


def _save(keys: list[dict]):
    write("INSERT INTO settings VALUES ('idp_keys', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (json.dumps(keys),))


def _new_key() -> dict:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                          serialization.NoEncryption()).decode()
    kid = secrets.token_hex(8)
    return {"kid": kid, "created": time.time(), "key": vault.encrypt("idp:" + kid, pem)}


def keys() -> list[dict]:
    """Stored keys, oldest first; the last one signs. Creates the first key on demand."""
    with _lock:
        ks = _load()
        if not ks:
            ks = [_new_key()]
            _save(ks)
        return ks


def rotate() -> str:
    """New signing key; the previous one stays published so tokens it signed still verify."""
    with _lock:
        ks = (_load()[-1:] + [_new_key()])
        _save(ks)
        return ks[-1]["kid"]


def reencrypt(new_aes) -> int:
    """Master key rotation (vault.rotate_key): re-encrypt the signing keys with the new master key."""
    ks = _load()
    for k in ks:
        k["key"] = vault.encrypt("idp:" + k["kid"], vault.decrypt("idp:" + k["kid"], k["key"]), new_aes)
    if ks:
        _save(ks)
    return len(ks)


def _private(k: dict):
    if k["kid"] not in _cache:
        from cryptography.hazmat.primitives import serialization
        _cache[k["kid"]] = serialization.load_pem_private_key(vault.decrypt("idp:" + k["kid"], k["key"]).encode(), None)
    return _cache[k["kid"]]


def jwks() -> dict:
    out = []
    for k in keys():
        n = _private(k).public_key().public_numbers()
        out.append({"kty": "RSA", "use": "sig", "alg": "RS256", "kid": k["kid"],
                    "n": _b64(n.n.to_bytes((n.n.bit_length() + 7) // 8, "big")),
                    "e": _b64(n.e.to_bytes((n.e.bit_length() + 7) // 8, "big"))})
    return {"keys": out}


def discovery() -> dict:
    return {"issuer": ISSUER, "jwks_uri": ISSUER + "/jwks", "response_types_supported": ["id_token"],
            "subject_types_supported": ["public"], "id_token_signing_alg_values_supported": ["RS256"],
            "scopes_supported": ["openid"],
            "claims_supported": ["sub", "aud", "exp", "iat", "nbf", "iss", "jti", "workspace", "pipeline", "ref", "sha",
                                 "run_id", "run_number", "step", "environment", "triggered_by", "approved_by"]}


def sign(claims: dict) -> str:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    k = keys()[-1]
    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT", "kid": k["kid"]}, separators=(",", ":")).encode())
    body = _b64(json.dumps(claims, separators=(",", ":")).encode())
    sig = _private(k).sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{body}.{_b64(sig)}"


class Denied(Exception):
    pass


def subject(ws: str, pipeline: str, ref: str, env: str | None) -> str:
    return f"workspace:{ws}:pipeline:{pipeline}:ref:{ref}" + (f":environment:{env}" if env else "")


def issue(rid: str, token_name: str, step: str, audience: str, environment: str | None = None, ttl=None) -> dict:
    """Checks who asks (see module doc) and returns {"token", "sub", "exp", "issuer"}. Raises Denied with the reason."""
    if not ISSUER:
        raise Denied("OIDC issuer disabled: set CONDUIT_PUBLIC_URL (the cloud must reach <url>/api/idp)")
    if not isinstance(audience, str) or not 0 < len(audience) <= 200:
        raise Denied("audience: a string, e.g. sts.amazonaws.com")
    r = one("SELECT pipeline, status, agent, steps, meta, number, workspace FROM runs WHERE id=?", (rid,))
    if not r:
        raise Denied("unknown run")
    if r["status"] != "running":
        raise Denied(f"run is {r['status']}, not running")
    if not r["agent"] or r["agent"].split("@")[0] != token_name:
        raise Denied("only the agent that claimed the run gets tokens (not local --report runs)")
    st = next((s for s in json.loads(r["steps"] or "[]") if s.get("name") == step), None)
    if not st or st.get("status") not in ("running", "waiting"):
        raise Denied(f"step {step!r} is not running")
    m = json.loads(r["meta"] or "{}")
    ref = m.get("ref") or ""
    if not ref:
        raise Denied("run has no branch")
    approved_by = None
    if environment:
        if not ENV_RX.match(str(environment)):
            raise Denied("environment: letters, digits, _ and -, at most 32")
        a = one("SELECT status, by FROM approvals WHERE run=? AND step=?", (rid, step))
        if not a or a["status"] != "approved":
            raise Denied(f"environment {environment!r} needs a human approval in this step (ctx.approve) first")
        approved_by = a["by"]
    ttl = max(60, min(TTL_MAX, int(ttl or TTL_DEFAULT)))
    now = int(time.time())
    ws = r["workspace"] or "default"
    if any(":" in x for x in (ws, r["pipeline"], ref)):   # would make sub ambiguous for a cloud's StringLike condition
        raise Denied("workspace, pipeline and branch must not contain ':'")
    c = {"iss": ISSUER, "sub": subject(ws, r["pipeline"], ref, environment), "aud": audience,
         "iat": now, "nbf": now - 5, "exp": now + ttl, "jti": secrets.token_hex(12),
         "workspace": ws, "pipeline": r["pipeline"], "ref": ref, "run_id": rid, "run_number": r["number"],
         "step": step, "triggered_by": m.get("by") or ""}
    if m.get("sha"):
        c["sha"] = m["sha"]
    if environment:
        c["environment"], c["approved_by"] = environment, approved_by
    return {"token": sign(c), "sub": c["sub"], "exp": c["exp"], "issuer": ISSUER}
