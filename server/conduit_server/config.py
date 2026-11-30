"""Static configuration from YAML, overridden by environment variables.

Order (highest first): environment variable > YAML file > built-in default.
The file is read from $CONDUIT_CONFIG, else /etc/conduit/conduit.yaml if it exists. Every YAML key maps to exactly one
environment variable (table KEYS); the loader only fills variables that are not already set, so the rest of
the server keeps reading os.environ. Unknown keys are an error (typos must not be silently ignored).
Secrets do not belong in the file: use the *_file keys.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

DEFAULT_PATH = "/etc/conduit/conduit.yaml"

# YAML path -> (environment variable, default shown by `server.py config`)
KEYS = {
    "server.port": ("PORT", "8000"),
    "server.base_path": ("CONDUIT_BASE", ""),
    "server.public_url": ("CONDUIT_PUBLIC_URL", ""),
    "server.data_dir": ("CONDUIT_DATA", "./data"),
    "server.insecure_cookie": ("CONDUIT_INSECURE_COOKIE", "0"),
    "security.master_key_file": ("CONDUIT_MASTER_KEY_FILE", "<data_dir>/master.key"),
    "security.create_master_key": ("CONDUIT_CREATE_KEY", "0"),
    "security.agent_token_file": ("CONDUIT_AGENT_TOKEN_FILE", ""),
    "oidc.issuer": ("CONDUIT_OIDC_ISSUER", ""),
    "oidc.client_id": ("CONDUIT_OIDC_CLIENT_ID", ""),
    "oidc.client_secret_file": ("CONDUIT_OIDC_CLIENT_SECRET_FILE", ""),
    "oidc.allowed": ("CONDUIT_OIDC_ALLOWED", ""),
    "oidc.label": ("CONDUIT_OIDC_LABEL", "Keycloak"),
    "oidc.password_login": ("CONDUIT_OIDC_PASSWORD_LOGIN", "1"),
    "oidc.default_role": ("CONDUIT_OIDC_DEFAULT_ROLE", "viewer"),
    "server.max_streams": ("CONDUIT_MAX_STREAMS", "64"),
    "server.agent_timeout": ("CONDUIT_AGENT_TIMEOUT", "120"),
    "server.verify_timeout": ("CONDUIT_VERIFY_TIMEOUT", "900"),
    "retention.keep_runs": ("CONDUIT_KEEP_RUNS", "0"),
    "retention.keep_days": ("CONDUIT_KEEP_DAYS", "0"),
    "retention.archive": ("CONDUIT_ARCHIVE", ""),
    "retention.s3_endpoint": ("CONDUIT_S3_ENDPOINT", ""),
    "retention.s3_region": ("CONDUIT_S3_REGION", "us-east-1"),
    "retention.s3_key_secret": ("CONDUIT_S3_KEY_SECRET", "S3_ACCESS_KEY_ID"),
    "retention.s3_secret_secret": ("CONDUIT_S3_SECRET_SECRET", "S3_SECRET_ACCESS_KEY"),
    "server.trusted_proxies": ("CONDUIT_TRUSTED_PROXIES", "1"),
    "server.trigger_depth": ("CONDUIT_TRIGGER_DEPTH", "3"),
    "server.requeue_max": ("CONDUIT_REQUEUE_MAX", "2"),
    "server.max_runs": ("CONDUIT_MAX_RUNS", "0"),
    "artifacts.store": ("CONDUIT_ARTIFACTS", ""),
    "artifacts.max_mb": ("CONDUIT_ARTIFACT_MAX_MB", "200"),
    "security.audit_days": ("CONDUIT_AUDIT_DAYS", "180"),
    "hooks.max_runs": ("CONDUIT_HOOK_MAX_RUNS", "6"),
    "hooks.ignore_senders": ("CONDUIT_HOOK_IGNORE_SENDERS", ""),
    "hooks.status_secret": ("CONDUIT_GITHUB_STATUS_SECRET", "GITHUB_STATUS_TOKEN"),
    "notify.secret": ("CONDUIT_NOTIFY_SECRET", "NOTIFY_URL"),
    "notify.format": ("CONDUIT_NOTIFY_FORMAT", "json"),
    "ondemand.nomad_addr": ("CONDUIT_ONDEMAND_NOMAD", ""),
    "ondemand.nomad_token_file": ("CONDUIT_ONDEMAND_NOMAD_TOKEN_FILE", ""),
    "ondemand.job": ("CONDUIT_ONDEMAND_JOB", "conduit-agent-ondemand"),
    "ondemand.namespace": ("CONDUIT_ONDEMAND_NAMESPACE", "default"),
    "ondemand.max": ("CONDUIT_ONDEMAND_MAX", "4"),
    "ondemand.parallel": ("CONDUIT_ONDEMAND_PARALLEL", "1"),
    "ondemand.interval": ("CONDUIT_ONDEMAND_INTERVAL", "10"),
    "workspaces": ("CONDUIT_WORKSPACES", ""),
}

source: dict[str, str] = {}   # env name -> "env" | "file" (for `server.py config`)


def _flatten(d, prefix=""):
    for k, v in d.items():
        key = f"{prefix}{k}"
        if key == "workspaces" and isinstance(v, dict):   # {name: title | {title, approvers, auto_approve}} -> JSON
            yield key, json.dumps({n: (t if isinstance(t, dict) else (t or n)) for n, t in v.items()})
        elif isinstance(v, dict):
            yield from _flatten(v, key + ".")
        else:
            yield key, v


def _str(v) -> str:
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (list, tuple)):
        return ",".join(str(x) for x in v)
    return "" if v is None else str(v)


def load(path: str | None = None) -> str | None:
    """Fills os.environ from the YAML file. Returns the path used, or None."""
    for _, (env, _) in KEYS.items():
        if env in os.environ:
            source[env] = "env"
    path = path or os.environ.get("CONDUIT_CONFIG") or (DEFAULT_PATH if Path(DEFAULT_PATH).exists() else None)
    if not path:
        return None
    try:
        import yaml
    except ImportError:
        sys.exit(f"Config {path}: PyYAML missing (pip install pyyaml)")
    try:
        data = yaml.safe_load(Path(path).read_text()) or {}
    except (OSError, yaml.YAMLError) as e:
        sys.exit(f"Config {path}: {e}")
    if not isinstance(data, dict):
        sys.exit(f"Config {path}: top level must be a mapping")
    unknown = [k for k, _ in _flatten(data) if k not in KEYS]
    if unknown:
        sys.exit(f"Config {path}: unknown keys {', '.join(unknown)} (allowed: {', '.join(KEYS)})")
    for key, value in _flatten(data):
        env = KEYS[key][0]
        if env not in os.environ:
            os.environ[env] = _str(value)
            source[env] = "file"
    return path


def entries() -> list[dict]:
    """Same as describe(), structured for the admin page (read-only)."""
    out = []
    for key, (env, default) in KEYS.items():
        val = os.environ.get(env)
        out.append({"key": key, "env": env, "value": val if val is not None else default,
                    "source": source.get(env, "default")})
    return out


def describe() -> str:
    """Effective configuration (values of *_file keys are paths, never secrets)."""
    lines = []
    for key, (env, default) in KEYS.items():
        val = os.environ.get(env)
        lines.append(f"{key:28} {env:30} {val if val is not None else default!s:40} "
                     f"[{source.get(env, 'default')}]")
    return "\n".join(lines)
