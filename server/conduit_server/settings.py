"""Settings read from the environment (filled from YAML by ``conduit_server.config``). One place, read once at import."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent.parent
BASE = os.environ.get("CONDUIT_BASE", "").rstrip("/")
PORT = int(os.environ.get("PORT", 8000))
DATA = Path(os.environ.get("CONDUIT_DATA", SERVER_DIR / "data"))
STATIC = SERVER_DIR / "static"
VERSION = os.environ.get("CONDUIT_VERSION", "dev")   # set by the image build (Git commit)
SECURE_COOKIE = os.environ.get("CONDUIT_INSECURE_COOKIE") != "1"
SESSION_TTL = 12 * 3600
MAX_BODY = 2 * 1024 * 1024
MAX_STREAMS = int(os.environ.get("CONDUIT_MAX_STREAMS", 64))   # each SSE stream holds one thread
AGENT_TIMEOUT = int(os.environ.get("CONDUIT_AGENT_TIMEOUT", 120))   # s without a sign of life -> run failed (agent lost)
VERIFY_TIMEOUT = int(os.environ.get("CONDUIT_VERIFY_TIMEOUT", 900))   # s to verify a deploy of a lost agent in Nomad
PROXY_HOPS = max(1, int(os.environ.get("CONDUIT_TRUSTED_PROXIES", 1)))   # reverse proxies in front that append to X-Forwarded-For

# Master key for secrets. Required in the container (on Unraid under appdata, NOT on the NFS share with the DB);
# without the variable (local development) data/master.key is created.
KEY_FILE = os.environ.get("CONDUIT_MASTER_KEY_FILE")
CREATE_KEY = os.environ.get("CONDUIT_CREATE_KEY") == "1"
AGENT_TOKEN_FILE = os.environ.get("CONDUIT_AGENT_TOKEN_FILE")

NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
MIN_PASSWORD = 12

ROLES = ("admin", "dev", "viewer")
SSO_DEFAULT_ROLE = os.environ.get("CONDUIT_OIDC_DEFAULT_ROLE", "viewer")
if SSO_DEFAULT_ROLE not in ROLES:
    sys.exit(f"oidc.default_role must be {'/'.join(ROLES)}, not {SSO_DEFAULT_ROLE!r}")
