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
                sys.exit(f"Master-Schlüssel fehlt: {path} (anlegen: python3 -c 'import secrets;print(secrets.token_hex(32))')")
            write_private(path, secrets.token_hex(32) + "\n")
            print(f"WARNUNG: neuer Master-Schlüssel {path}, sichern (ohne ihn sind die Secrets verloren)", file=sys.stderr)
        _aes = _aesgcm(load_key(path))
    return _aes


def load_key(path) -> bytes:
    raw = bytes.fromhex(Path(path).read_text().strip())
    if len(raw) != 32:
        sys.exit(f"Master-Schlüssel {path}: 64 Hex-Zeichen (32 Byte) erwartet")
    return raw


def encrypt(name: str, value: str, aes=None) -> str:
    nonce = secrets.token_bytes(12)   # name as AAD: a ciphertext can't be moved under another name
    return PREFIX + base64.b64encode(nonce + (aes or master_key()).encrypt(nonce, value.encode(), name.encode())).decode()


def decrypt(name: str, stored: str, aes=None) -> str:
    if not stored.startswith(PREFIX):
        raise ValueError(f"Secret {name}: unverschlüsselt in der DB")
    raw = base64.b64decode(stored[len(PREFIX):])
    return (aes or master_key()).decrypt(raw[:12], raw[12:], name.encode()).decode()


def store_secret(name: str, value: str, by: str):
    write("INSERT INTO secrets VALUES (?,?,?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value, "
          "updated=excluded.updated, updated_by=excluded.updated_by", (name, encrypt(name, value), time.time(), by))


def secret_value(name: str, ws: str | None) -> str:
    """Workspace secret (stored as ``ws/NAME``) before the global ``NAME``."""
    for key in ([f"{ws}/{name}"] if ws else []) + [name]:
        r = db().execute("SELECT value FROM secrets WHERE name=?", (key,)).fetchone()
        if r:
            return decrypt(key, r["value"])
    raise KeyError(name)


def migrate_secrets():
    """Encrypt old plain-text secrets; check that all encrypted ones open with this key."""
    from cryptography.exceptions import InvalidTag
    for r in db().execute("SELECT name, value FROM secrets").fetchall():
        if r["value"].startswith(PREFIX):
            try:
                decrypt(r["name"], r["value"])
            except InvalidTag:
                sys.exit(f"Secret {r['name']} passt nicht zum Master-Schlüssel (falscher Schlüssel?) – Abbruch")
        else:
            write("UPDATE secrets SET value=? WHERE name=?", (encrypt(r["name"], r["value"]), r["name"]))
            print(f"Secret {r['name']} verschlüsselt", flush=True)


def rotate_key(new_path):
    new = _aesgcm(load_key(new_path))
    stored = db().execute("SELECT name, value FROM secrets").fetchall()
    plain = {r["name"]: decrypt(r["name"], r["value"]) for r in stored}   # decrypt everything before writing
    with transaction() as c:
        for n, v in plain.items():
            c.execute("UPDATE secrets SET value=? WHERE name=?", (encrypt(n, v, new), n))
    print(f"{len(plain)} Secrets mit neuem Schlüssel verschlüsselt. Jetzt {new_path} als Master-Schlüssel einsetzen.")
