"""Secrets at rest: AES-256-GCM with a master key kept apart from the database (package ``cryptography``)."""
from __future__ import annotations

import base64
import os
import secrets
import sys
import time
from pathlib import Path

from .settings import CREATE_KEY, DATA, KEY_FILE
from .store import db, transaction, write

PREFIX = "v1:"
_aes = None


def _aesgcm(key: bytes):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return AESGCM(key)


def write_private(path, text: str):
    """Create a file readable by the owner only; fails if it already exists."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, text.encode())
    finally:
        os.close(fd)


def master_key():
    """Loads the 32-byte key (64 hex chars). Missing key = no start (no silent plain text)."""
    global _aes
    if _aes is None:
        path = Path(KEY_FILE) if KEY_FILE else DATA / "master.key"
        if not path.exists():
            if KEY_FILE and not CREATE_KEY:
                sys.exit(f"master key missing: {path} (set CONDUIT_CREATE_KEY=1 to generate it on "
                     "first start, or create it: python3 -c 'import secrets;print(secrets.token_hex(32))')")
            write_private(path, secrets.token_hex(32) + "\n")
            print(f"WARNING: new master key {path}, back it up (without it the secrets are lost)", file=sys.stderr)
        _aes = _aesgcm(load_key(path))
    return _aes


def load_key(path) -> bytes:
    raw = bytes.fromhex(Path(path).read_text().strip())
    if len(raw) != 32:
        sys.exit(f"master key {path}: expected 64 hex characters (32 bytes)")
    return raw


def encrypt(name: str, value: str, aes=None) -> str:
    nonce = secrets.token_bytes(12)   # name as AAD: a ciphertext can't be moved under another name
    return PREFIX + base64.b64encode(nonce + (aes or master_key()).encrypt(nonce, value.encode(), name.encode())).decode()


def decrypt(name: str, stored: str, aes=None) -> str:
    if not stored.startswith(PREFIX):
        raise ValueError(f"Secret {name}: unencrypted in the DB")
    raw = base64.b64decode(stored[len(PREFIX):])
    return (aes or master_key()).decrypt(raw[:12], raw[12:], name.encode()).decode()


TYPES = ("", "key", "token", "login", "file")   # text, SSH private key, access token, username:password, config file


def store_secret(name: str, value: str, by: str, kind: str = ""):
    write("INSERT INTO secrets (name,value,updated,updated_by,type) VALUES (?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
          "value=excluded.value, updated=excluded.updated, updated_by=excluded.updated_by, type=excluded.type",
          (name, encrypt(name, value), time.time(), by, kind))


def secret_value(name: str, ws: str | None) -> str:
    """Workspace secret (stored as ``ws/NAME``) before the global ``NAME``."""
    return secret(name, ws)[0]


def secret(name: str, ws: str | None) -> tuple[str, str, str]:
    """(value, type, stored key) of the workspace secret before the global one."""
    for key in ([f"{ws}/{name}"] if ws else []) + [name]:
        r = db().execute("SELECT value, type FROM secrets WHERE name=?", (key,)).fetchone()
        if r:
            return decrypt(key, r["value"]), r["type"] or "", key
    raise KeyError(name)


def migrate_secrets():
    """Encrypt old plain-text secrets; check that all encrypted ones open with this key."""
    from cryptography.exceptions import InvalidTag
    for r in db().execute("SELECT name, value FROM secrets").fetchall():
        if r["value"].startswith(PREFIX):
            try:
                decrypt(r["name"], r["value"])
            except InvalidTag:
                sys.exit(f"Secret {r['name']} does not match the master key (wrong key?) – aborting")
        else:
            write("UPDATE secrets SET value=? WHERE name=?", (encrypt(r["name"], r["value"]), r["name"]))
            print(f"Secret {r['name']} encrypted", flush=True)
    # Secrets without a type (older versions): private keys by their content, Git credentials of jobs as tokens.
    git = {r["git_secret"] for r in db().execute("SELECT git_secret FROM jobs WHERE git_secret != ''")}
    for r in db().execute("SELECT name, value FROM secrets WHERE type = '' OR type IS NULL").fetchall():
        v = decrypt(r["name"], r["value"]).lstrip()
        kind = "key" if v.startswith("-----BEGIN") else "token" if r["name"].split("/")[-1] in git else ""
        if kind:
            write("UPDATE secrets SET type=? WHERE name=?", (kind, r["name"]))
            print(f"Secret {r['name']}: type {kind}", flush=True)


def rotate_key(new_path):
    new = _aesgcm(load_key(new_path))
    stored = db().execute("SELECT name, value FROM secrets").fetchall()
    plain = {r["name"]: decrypt(r["name"], r["value"]) for r in stored}   # decrypt everything before writing
    with transaction() as c:
        for n, v in plain.items():
            c.execute("UPDATE secrets SET value=? WHERE name=?", (encrypt(n, v, new), n))
    from . import idp
    n = idp.reencrypt(new)
    print(f"{len(plain)} secrets and {n} OIDC signing key(s) encrypted with the new key. Now install {new_path} as the master key.")
