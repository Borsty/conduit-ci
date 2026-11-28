"""cicd-Server: Web-UI, API für Runner/Agents, Secrets. Nur Python-Standardbibliothek + SQLite.

    python3 server.py serve                 # Port 8000, Daten in $CICD_DATA (Standard ./data)
    python3 server.py adduser <name> [admin|dev|viewer]   # Passwort von stdin, Standard admin
    python3 server.py token <name>          # Runner-/Agent-Token anlegen, wird einmal ausgegeben
    python3 server.py setsecret <NAME>      # Secret-Wert von stdin (z. B. für Skripte ohne UI-Login)
    python3 server.py rotate-key <neu.key>  # alle Secrets auf neuen Master-Schlüssel umschlüsseln
    python3 server.py config                # wirksame Konfiguration (YAML + Umgebung) anzeigen

Code: Paket ``conduit/`` (Aufbau in conduit/__init__.py). Auth: Browser per Session-Cookie, Agents per Bearer-Token.
Läuft hinter nginx unter dem Pfad $CICD_BASE (Standard /CICD).
"""
import re
import sys
from http.server import ThreadingHTTPServer

from conduit import accounts, config, poller, store, vault
from conduit.settings import BASE, DATA, PORT, ROLES
import conduit.api  # noqa: F401  (registers the routes)
from conduit.web import Handler


def serve():
    vault.master_key()
    vault.migrate_secrets()
    accounts.bootstrap_agent_token()
    poller.start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    print(f"cicd-Server auf :{PORT}{BASE}/ (Daten: {DATA})", flush=True)
    srv.serve_forever()


def adduser(name, role="admin"):   # CLI = access to the server, so admin by default
    pw = sys.stdin.readline().rstrip("\n")
    try:
        accounts.require_password(pw)
    except ValueError as e:
        sys.exit(str(e))
    accounts.save_local_user(name, pw, role)
    print(f"Nutzer {name} gespeichert (Rolle {role})")


def setsecret(name):   # value on stdin, not in argv (ps, shell history)
    vault.master_key()
    vault.store_secret(name, sys.stdin.readline().rstrip("\n"), "cli")
    print(f"Secret {name} gespeichert")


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
    elif cmd == "config":
        print(config.describe())
    elif cmd == "token" and len(args) == 1:
        print(accounts.new_token(args[0]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
