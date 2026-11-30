"""conduit server: web UI, API for runners/agents, secrets. Python standard library + SQLite only.

    python3 server.py serve                 # port 8000, data in $CONDUIT_DATA (default ./data)
    python3 server.py adduser <name> [admin|dev|viewer]   # password from stdin, default admin
    python3 server.py token <name> [scope] [trigger]  # API token, printed once; scope: secret globs (* = all), trigger: pipeline globs (default - = none)
    python3 server.py setsecret <NAME>      # secret value from stdin (e.g. for scripts without a UI login)
    python3 server.py rotate-key <new.key> # re-encrypt all secrets with a new master key
    python3 server.py idp-rotate            # new OIDC signing key for pipeline ID tokens (previous one stays in the JWKS)
    python3 server.py cleanup [--dry-run]   # apply the retention policy now (also runs hourly)
    python3 server.py config                # show the effective configuration (YAML + environment)

Code: package ``conduit_server/`` (layout in conduit_server/__init__.py). Auth: browsers via session cookie, agents via bearer token.
Runs behind a reverse proxy under the path $CONDUIT_BASE (default: root).
"""
import re
import sys
from http.server import ThreadingHTTPServer

from conduit_server import accounts, config, idp, metrics, ondemand, poller, retention, runs, store, vault
from conduit_server.settings import AGENT_TIMEOUT, BASE, DATA, PORT, ROLES
import conduit_server.api  # noqa: F401  (registers the routes)
from conduit_server.web import Handler


def serve():
    vault.master_key()
    vault.migrate_secrets()
    accounts.bootstrap_agent_token()
    poller.start()
    runs.start_reaper(AGENT_TIMEOUT)
    metrics.start()
    retention.start()
    ondemand.start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    print(f"conduit server on :{PORT}{BASE}/ (data: {DATA})", flush=True)
    srv.serve_forever()


def adduser(name, role="admin"):   # CLI = access to the server, so admin by default
    pw = sys.stdin.readline().rstrip("\n")
    try:
        accounts.require_password(pw)
    except ValueError as e:
        sys.exit(str(e))
    accounts.save_local_user(name, pw, role)
    print(f"user {name} saved (role {role})")


def setsecret(name):   # value on stdin, not in argv (ps, shell history)
    vault.master_key()
    vault.store_secret(name, sys.stdin.readline().rstrip("\n"), "cli")
    print(f"secret {name} saved")


def rotate_key(path):
    vault.master_key()
    vault.rotate_key(path)


def main(argv):
    store.init_db()
    cmd, args = (argv[1] if len(argv) > 1 else "serve"), argv[2:]
    if cmd == "serve" and not args:
        serve()
    elif cmd == "rotate-key" and len(args) == 1:
        rotate_key(args[0])
    elif cmd == "adduser" and len(args) in (1, 2) and (len(args) == 1 or args[1] in ROLES):
        adduser(*args)
    elif cmd == "setsecret" and len(args) == 1 and re.fullmatch(r"[A-Za-z0-9_]{1,64}", args[0]):
        setsecret(args[0])
    elif cmd == "cleanup" and args in ([], ["--dry-run"]):
        vault.master_key()
        print(retention.cleanup(dry_run=bool(args)))
    elif cmd == "idp-rotate" and not args:
        vault.master_key()
        print(f"new OIDC signing key {idp.rotate()}")
    elif cmd == "config":
        print(config.describe())
    elif cmd == "token" and len(args) in (1, 2, 3):
        print(accounts.new_token(args[0], *args[1:]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
