"""cicd-Server: Web-UI, API für Runner/Agents, Secrets. Nur Python-Standardbibliothek + SQLite.

    python3 server.py serve                 # Port 8000, Daten in $CICD_DATA (Standard ./data)
    python3 server.py adduser <name> [admin|dev|viewer]   # Passwort von stdin, Standard admin
    python3 server.py token <name>          # Runner-/Agent-Token anlegen, wird einmal ausgegeben
    python3 server.py setsecret <NAME>      # Secret-Wert von stdin (z. B. für Skripte ohne UI-Login)
    python3 server.py rotate-key <neu.key>  # alle Secrets auf neuen Master-Schlüssel umschlüsseln
    python3 server.py config                # wirksame Konfiguration (YAML + Umgebung) anzeigen

Auth: Browser per Session-Cookie (Login), Runner/Agents per ``Authorization: Bearer <token>``.
Läuft hinter nginx unter dem Pfad $CICD_BASE (Standard /CICD).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, parse_qs, urlparse

import cicd_config

cicd_config.load()   # YAML before anything reads os.environ (env still wins)

import cicd_mcp as mcp_mod  # noqa: E402
import cicd_oidc as oidc  # noqa: E402

BASE = os.environ.get("CICD_BASE", "/CICD").rstrip("/")
DATA = Path(os.environ.get("CICD_DATA", Path(__file__).parent / "data"))
STATIC = Path(__file__).parent / "static"
SESSION_TTL = 12 * 3600
SECURE_COOKIE = os.environ.get("CICD_INSECURE_COOKIE") != "1"
MAX_BODY = 2 * 1024 * 1024
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
# Master-Schlüssel für Secrets. Im Container Pflicht (liegt auf Unraid unter appdata, NICHT auf dem NFS-Share mit der DB);
# ohne Variable (lokale Entwicklung) wird data/master.key angelegt.
KEY_FILE = os.environ.get("CICD_MASTER_KEY_FILE")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (name TEXT PRIMARY KEY, pw TEXT NOT NULL, created REAL);
CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, user TEXT, expires REAL);
CREATE TABLE IF NOT EXISTS tokens (hash TEXT PRIMARY KEY, name TEXT, created REAL, last_used REAL);
CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, name TEXT UNIQUE, repo TEXT, ref TEXT, file TEXT, created REAL);
CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, job TEXT, pipeline TEXT, status TEXT, source TEXT,
  steps TEXT, meta TEXT, created REAL, started REAL, finished REAL, agent TEXT, number INTEGER);
CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT, t REAL, kind TEXT, step TEXT, data TEXT);
CREATE INDEX IF NOT EXISTS events_run ON events(run, seq);
CREATE TABLE IF NOT EXISTS secrets (name TEXT PRIMARY KEY, value TEXT, updated REAL, updated_by TEXT);
CREATE TABLE IF NOT EXISTS monitor (pipeline TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS artifacts (id INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT, pipeline TEXT, number INTEGER,
  step TEXT, kind TEXT, name TEXT, digest TEXT, t REAL);
CREATE TABLE IF NOT EXISTS deployments (id INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT, pipeline TEXT, number INTEGER,
  step TEXT, cluster TEXT, namespace TEXT, job TEXT, image TEXT, t REAL);
CREATE TABLE IF NOT EXISTS clusters (name TEXT PRIMARY KEY, addr_secret TEXT, token_secret TEXT,
  status TEXT, reported REAL, reporter TEXT);
CREATE TABLE IF NOT EXISTS workspaces (name TEXT PRIMARY KEY, title TEXT, created REAL);
CREATE TABLE IF NOT EXISTS approvals (run TEXT, step TEXT, status TEXT, message TEXT, asked REAL, decided REAL, by TEXT,
  PRIMARY KEY (run, step));
"""

_local = threading.local()
_lock = threading.Lock()  # SQLite-Schreibzugriffe serialisieren
_login_fail: dict[str, list[float]] = {}


def db() -> sqlite3.Connection:
    c = getattr(_local, "c", None)
    if c is None:
        DATA.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(DATA / "cicd.db", timeout=10)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=DELETE")  # WAL ist auf NFS/FUSE unzuverlässig
        _local.c = c
    return c


# ---------- Secrets-Verschlüsselung (AES-256-GCM, Paket "cryptography") ----------
_aes = None


def master_key() -> "AESGCM":
    """Lädt den 32-Byte-Schlüssel (64 Hex-Zeichen). Fehlt er, startet der Server nicht (kein stiller Klartext)."""
    global _aes
    if _aes is None:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        path = Path(KEY_FILE) if KEY_FILE else DATA / "master.key"
        if not path.exists():
            if KEY_FILE and os.environ.get("CICD_CREATE_KEY") != "1":
                sys.exit(f"Master-Schlüssel fehlt: {path} (anlegen: python3 -c 'import secrets;print(secrets.token_hex(32))')")
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.write(fd, (secrets.token_hex(32) + "\n").encode())
            os.close(fd)
            print(f"WARNUNG: neuer Master-Schlüssel {path}, sichern (ohne ihn sind die Secrets verloren)", file=sys.stderr)
        _aes = AESGCM(load_key(path))
    return _aes


def load_key(path) -> bytes:
    raw = bytes.fromhex(Path(path).read_text().strip())
    if len(raw) != 32:
        sys.exit(f"Master-Schlüssel {path}: 64 Hex-Zeichen (32 Byte) erwartet")
    return raw


def enc(name: str, value: str, aes=None) -> str:
    nonce = secrets.token_bytes(12)   # Name als AAD: Chiffrat lässt sich nicht unter anderem Namen unterschieben
    return "v1:" + base64.b64encode(nonce + (aes or master_key()).encrypt(nonce, value.encode(), name.encode())).decode()


def dec(name: str, stored: str, aes=None) -> str:
    if not stored.startswith("v1:"):
        raise ValueError(f"Secret {name}: unverschlüsselt in der DB")
    raw = base64.b64decode(stored[3:])
    return (aes or master_key()).decrypt(raw[:12], raw[12:], name.encode()).decode()


def migrate_secrets():
    """Alte Klartext-Secrets verschlüsseln; prüfen, dass alle vorhandenen mit diesem Schlüssel lesbar sind."""
    from cryptography.exceptions import InvalidTag
    for r in db().execute("SELECT name, value FROM secrets").fetchall():
        if r["value"].startswith("v1:"):
            try:
                dec(r["name"], r["value"])
            except InvalidTag:
                sys.exit(f"Secret {r['name']} passt nicht zum Master-Schlüssel (falscher Schlüssel?) – Abbruch")
        else:
            write("UPDATE secrets SET value=? WHERE name=?", (enc(r["name"], r["value"]), r["name"]))
            print(f"Secret {r['name']} verschlüsselt", flush=True)


def rotate_key(new_path):
    new = __import__("cryptography.hazmat.primitives.ciphers.aead", fromlist=["AESGCM"]).AESGCM(load_key(new_path))
    rows = db().execute("SELECT name, value FROM secrets").fetchall()
    plain = {r["name"]: dec(r["name"], r["value"]) for r in rows}   # erst alles entschlüsseln, dann schreiben
    with _lock:
        for n, v in plain.items():
            db().execute("UPDATE secrets SET value=? WHERE name=?", (enc(n, v, new), n))
        commit()
    print(f"{len(plain)} Secrets mit neuem Schlüssel verschlüsselt. Jetzt {new_path} als Master-Schlüssel einsetzen.")


def init_db():
    with _lock:
        db().executescript(SCHEMA)
        cols = {r[1] for r in db().execute("PRAGMA table_info(jobs)")}
        for col, typ in (("folder", "TEXT DEFAULT ''"), ("tags", "TEXT DEFAULT '[]'")):   # Migration ab 2026-11-28
            if col not in cols:
                db().execute(f"ALTER TABLE jobs ADD COLUMN {col} {typ}")
        for t in ("jobs", "runs", "clusters"):   # Workspaces, Migration ab 2026-11-28
            if "workspace" not in {r[1] for r in db().execute(f"PRAGMA table_info({t})")}:
                db().execute(f"ALTER TABLE {t} ADD COLUMN workspace TEXT DEFAULT 'default'")
        ucols = {r[1] for r in db().execute("PRAGMA table_info(users)")}
        for col, typ in (("role", "TEXT DEFAULT 'admin'"), ("sso", "INTEGER DEFAULT 0"), ("last_login", "REAL")):   # Rollen ab 2026-11-28;
            if col not in ucols:                                                                                     # Bestandsnutzer bleiben Admin
                db().execute(f"ALTER TABLE users ADD COLUMN {col} {typ}")
        db().execute("INSERT OR IGNORE INTO workspaces VALUES ('default', 'Standard', ?)", (time.time(),))
        commit()


def clean_ws(v) -> str:
    """Workspace muss existieren; leer → default."""
    w = str(v or "default").strip()
    if not db().execute("SELECT 1 FROM workspaces WHERE name=?", (w,)).fetchone():
        raise ValueError(f"Workspace {w!r} gibt es nicht")
    return w


def ws_of_pipeline(pl: str) -> str:
    r = db().execute("SELECT workspace FROM jobs WHERE name=?", (pl,)).fetchone()
    return r["workspace"] if r and r["workspace"] else "default"


def secret_value(sname: str, ws: str | None):
    """Workspace-Secret (gespeichert als ``ws/NAME``) vor globalem ``NAME``."""
    for key in ([f"{ws}/{sname}"] if ws else []) + [sname]:
        r = db().execute("SELECT value FROM secrets WHERE name=?", (key,)).fetchone()
        if r:
            return dec(key, r["value"])
    raise KeyError(sname)


def new_run(job, pipeline, source, meta, ws, steps="[]") -> str:
    rid = uuid.uuid4().hex[:12]
    write("INSERT INTO runs (id,job,pipeline,status,source,steps,meta,created,number,workspace) VALUES (?,?,?,?,?,?,?,?,?,?)",
          (rid, job, pipeline, "queued", source, steps, json.dumps(meta), time.time(), next_number(pipeline), ws))
    return rid


def clean_folder(v) -> str:
    """Ordnerpfad ``team/backend``: Segmente wie Namen, ohne leere, höchstens 5 Ebenen."""
    parts = [x.strip() for x in str(v or "").strip("/").split("/") if x.strip()]
    if len(parts) > 5 or not all(NAME_RE.match(x) and x.strip(".") for x in parts):
        raise ValueError("Ordner: Segmente aus A-Z, 0-9, _.- getrennt durch /, höchstens 5 Ebenen")
    return "/".join(parts)


def clean_tags(v) -> list[str]:
    """Tags als Liste oder Komma-Text; klein, eindeutig, je höchstens 32 Zeichen, höchstens 20."""
    items = v if isinstance(v, list) else str(v or "").split(",")
    out = []
    for t in (str(x).strip().lower() for x in items):
        if t and t not in out:
            if not re.fullmatch(r"[a-z0-9_.:-]{1,32}", t):
                raise ValueError(f"Tag {t!r}: nur a-z, 0-9, _.:- (max. 32 Zeichen)")
            out.append(t)
    return out[:20]


def hash_pw(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${h.hex()}"


def check_pw(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
        return hmac.compare_digest(hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex(), h)
    except Exception:
        return False


def tok_hash(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


def new_token(name: str) -> str:
    t = "cicd_" + secrets.token_urlsafe(32)
    with _lock:
        db().execute("INSERT INTO tokens VALUES (?,?,?,NULL)", (tok_hash(t), name, time.time()))
        commit()
    return t


def new_session(user: str) -> str:
    """Legt eine Session an und gibt den Set-Cookie-Wert zurück."""
    now, sid = time.time(), secrets.token_urlsafe(32)
    write("DELETE FROM sessions WHERE expires<?", (now,))
    write("INSERT INTO sessions VALUES (?,?,?)", (sid, user, now + SESSION_TTL))
    return f"cicd_session={sid}; Path={BASE}/; HttpOnly; SameSite=Strict; Max-Age={SESSION_TTL}" + ("; Secure" if SECURE_COOKIE else "")


def bootstrap_agent_token():
    """Docker Compose: legt beim ersten Start ein Agent-Token an und schreibt es in $CICD_AGENT_TOKEN_FILE
    (gemeinsames Volume mit dem Agent-Container). Existiert die Datei, passiert nichts."""
    path = os.environ.get("CICD_AGENT_TOKEN_FILE")
    if not path or Path(path).exists():
        return
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, (new_token("agent-docker") + "\n").encode())
    os.close(fd)
    print(f"Agent-Token angelegt: {path} (Name agent-docker)", flush=True)


_changed = threading.Condition()   # weckt SSE-Streams nach jedem Schreibzugriff
_gen = 0
STREAM_SLOTS = threading.BoundedSemaphore(int(os.environ.get("CICD_MAX_STREAMS", 64)))   # je Stream ein Thread
DONE = ("success", "failed", "cancelled")


ROLES = ("admin", "dev", "viewer")
SSO_DEFAULT_ROLE = os.environ.get("CICD_OIDC_DEFAULT_ROLE", "viewer")
if SSO_DEFAULT_ROLE not in ROLES:
    sys.exit(f"oidc.default_role muss {'/'.join(ROLES)} sein, nicht {SSO_DEFAULT_ROLE!r}")


def role_of(user: str) -> str | None:
    r = db().execute("SELECT role FROM users WHERE name=?", (user,)).fetchone()
    return r["role"] if r and r["role"] in ROLES else None


def admin_count() -> int:
    return db().execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0]


def admin_only(m: str, p: str) -> bool:
    """Routen, die nur Admins dürfen (Tokens erreichen sie nie, siehe user_only)."""
    if p.startswith(("/users", "/config", "/tokens")) or p == "/monitor/key":
        return True
    return m in ("PUT", "DELETE") and p.startswith(("/workspaces/", "/secrets/"))


def commit():
    global _gen
    db().commit()
    with _changed:
        _gen += 1
        _changed.notify_all()


def write(sql, args=()):
    with _lock:
        cur = db().execute(sql, args)
        commit()
        return cur


def run_row(r) -> dict:
    d = dict(r)
    d["steps"] = json.loads(d["steps"] or "[]")
    d["meta"] = json.loads(d["meta"] or "{}")
    return d


def apply_events(run_id: str, events: list[dict]):
    """Speichert Ereignisse und führt Status von Run und Steps nach."""
    r = db().execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if not r:
        raise KeyError(run_id)
    steps = {s["name"]: s for s in json.loads(r["steps"] or "[]")}
    status, started, finished = r["status"], r["started"], r["finished"]
    route = None
    rows, arts, deps, clus, appr = [], [], [], [], []
    ws = r["workspace"] or "default"
    for ev in events[:5000]:
        kind = str(ev.get("kind", ""))[:32]
        t = float(ev.get("t", time.time()))
        step = ev.get("step")
        if kind == "run_start":
            status, started = "running", started or t
        elif kind == "step_start" and step in steps:
            steps[step].update(status="running", started=t, image=ev.get("image"))
        elif kind == "step_end" and step in steps:
            steps[step].update(status=ev.get("status"), duration=ev.get("duration"), reason=ev.get("reason"))
        elif kind == "run_end":
            status, finished = ev.get("status", "failed"), t
            for s in steps.values():
                if s.get("status") in (None, "pending", "running"):
                    s["status"] = "skipped" if s.get("status") != "running" else status
        elif kind == "artifact":
            arts.append((run_id, r["pipeline"], r["number"], str(step)[:64], str(ev.get("type", "image"))[:16],
                         str(ev.get("name", ""))[:300], str(ev.get("digest") or "")[:100], t))
        elif kind == "deploy":
            c = str(ev.get("cluster") or "default")[:64]
            deps.append((run_id, r["pipeline"], r["number"], str(step)[:64], c, str(ev.get("namespace") or "default")[:64],
                         str(ev.get("job", ""))[:200], str(ev.get("image") or "")[:300], t))
            clus.append((c, str(ev.get("addr_secret") or "NOMAD_ADDR")[:64], str(ev.get("token_secret", "NOMAD_TOKEN") or "")[:64], ws))   # "" = ohne ACLs
        elif kind == "approval" and step in steps:
            appr.append((run_id, str(step)[:64], str(ev.get("message") or "")[:500], t))
            steps[step]["status"] = "waiting"
        elif kind == "route":
            route = str(ev.get("path") or "")[:20]
        rows.append((run_id, t, kind, str(step)[:64] if step else None, json.dumps(ev, ensure_ascii=False)[:20000]))
    with _lock:
        db().executemany("INSERT INTO events (run,t,kind,step,data) VALUES (?,?,?,?,?)", rows)
        db().executemany("INSERT INTO artifacts (run,pipeline,number,step,kind,name,digest,t) VALUES (?,?,?,?,?,?,?,?)", arts)
        db().executemany("INSERT INTO deployments (run,pipeline,number,step,cluster,namespace,job,image,t) "
                         "VALUES (?,?,?,?,?,?,?,?,?)", deps)
        # Cluster werden beim ersten Deploy angelegt; Secret-Namen folgen dem letzten Deploy
        db().executemany("INSERT INTO clusters (name,addr_secret,token_secret,workspace) VALUES (?,?,?,?) ON CONFLICT(name) DO UPDATE "
                         "SET addr_secret=excluded.addr_secret, token_secret=excluded.token_secret", clus)
        db().executemany("INSERT OR IGNORE INTO approvals (run,step,status,message,asked) VALUES (?,?,'pending',?,?)", appr)
        if status in ("success", "failed", "cancelled"):   # offene Freigaben verfallen mit dem Run
            db().execute("UPDATE approvals SET status='expired' WHERE run=? AND status='pending'", (run_id,))
        if route:   # Weg aus der Entscheidungsmatrix (kit.route)
            db().execute("UPDATE runs SET meta=json_set(COALESCE(meta,'{}'),'$.route',?) WHERE id=?", (route, run_id))
        db().execute("UPDATE runs SET status=?, started=?, finished=?, steps=? WHERE id=?",
                     (status, started, finished, json.dumps(list(steps.values())), run_id))
        commit()


def monitor_data(ws=None) -> dict:
    """Pro markierter Pipeline: letzter Run (mit Steps), Verlauf, typische Dauer. Keine Logs, keine Secrets."""
    out = []
    for (pl,) in db().execute("SELECT pipeline FROM monitor ORDER BY pipeline").fetchall():
        if ws and ws_of_pipeline(pl) != ws:
            continue
        rows = [run_row(r) for r in db().execute("SELECT * FROM runs WHERE pipeline=? ORDER BY created DESC LIMIT 12", (pl,))]
        durs = sorted(r["finished"] - r["started"] for r in rows if r["status"] == "success" and r["started"] and r["finished"])
        last = rows[0] if rows else None
        if last:
            last = {k: last[k] for k in ("id", "number", "status", "created", "started", "finished", "steps", "source")} | {
                "meta": {k: last["meta"].get(k, "") for k in ("branch", "commit", "message", "by", "route", "parent")}}
        out.append({"pipeline": pl, "last": last, "history": [r["status"] for r in rows],
                    "typical": durs[len(durs) // 2] if durs else None})
    return {"now": time.time(), "pipelines": out}


def deploy_view(ws=None) -> dict:
    """Gebaute Images (letzte 50) und pro Nomad-Cluster: zuletzt gemeldeter Live-Zustand + letzte CI-Deploys je Job."""
    arts = [dict(r) for r in db().execute("SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run WHERE ?='' OR r.workspace=? "
                                          "ORDER BY a.t DESC LIMIT 50", (ws or "", ws or ""))]
    clusters = []
    for c in db().execute("SELECT * FROM clusters WHERE ?='' OR workspace=? ORDER BY name", (ws or "", ws or "")):
        last = {}
        for d in db().execute("SELECT * FROM deployments WHERE cluster=? ORDER BY t DESC LIMIT 200", (c["name"],)):
            last.setdefault(f'{d["namespace"]}/{d["job"]}', dict(d))
        clusters.append({"name": c["name"], "addr_secret": c["addr_secret"], "token_secret": c["token_secret"],
                         "reported": c["reported"], "reporter": c["reporter"], "workspace": c["workspace"],
                         "status": json.loads(c["status"]) if c["status"] else None, "deploys": list(last.values())})
    return {"now": time.time(), "artifacts": arts, "clusters": clusters}


def next_number(pipeline):
    r = db().execute("SELECT COALESCE(MAX(number),0)+1 FROM runs WHERE pipeline=?", (pipeline,)).fetchone()
    return r[0]


class Handler(BaseHTTPRequestHandler):
    server_version = "cicd"
    sys_version = ""

    def log_message(self, fmt, *args):  # kein Zugriffsprotokoll (Datenschutz, wie sjandt-web)
        pass

    # ---------- Hilfen ----------
    def send(self, code, body=None, ctype="application/json", headers=None):
        raw = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode())
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith(("application/json", "text/")) else ""))
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def err(self, code, msg):
        self.send(code, {"error": msg})

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("Body zu groß")
        raw = self.rfile.read(n) if n else b""
        return json.loads(raw) if raw else {}

    def ip(self):
        # Traefik hängt die echte Client-IP rechts an X-Forwarded-For an; linke Einträge sind fälschbar
        xff = [x.strip() for x in self.headers.get("X-Forwarded-For", "").split(",") if x.strip()]
        return xff[-1] if xff else self.headers.get("X-Real-IP") or self.client_address[0]

    def cookie_session(self):
        m = re.search(r"(?:^|;\s*)cicd_session=([A-Za-z0-9_-]+)", self.headers.get("Cookie", ""))
        if not m:
            return None
        r = db().execute("SELECT user, expires FROM sessions WHERE id=?", (m.group(1),)).fetchone()
        return r["user"] if r and r["expires"] > time.time() else None

    def bearer(self):
        a = self.headers.get("Authorization", "")
        if not a.startswith("Bearer "):
            return None
        h = tok_hash(a[7:].strip())
        r = db().execute("SELECT name FROM tokens WHERE hash=?", (h,)).fetchone()
        if r:
            write("UPDATE tokens SET last_used=? WHERE hash=?", (time.time(), h))
            return r["name"]
        return None

    def monitor_key_ok(self):
        k = self.headers.get("X-Monitor-Key", "")
        r = db().execute("SELECT v FROM settings WHERE k='monitor_key'").fetchone()
        return bool(k and r and hmac.compare_digest(tok_hash(k), r["v"]))

    def auth(self, allow_token=True):
        """Nutzer (Cookie) oder Token. Schreibende Cookie-Requests brauchen X-CICD (CSRF-Schutz)."""
        u = self.cookie_session()
        if u and role_of(u):
            if self.command != "GET" and self.headers.get("X-CICD") != "1":
                return None
            return ("user", u)
        if allow_token:
            t = self.bearer()
            if t:
                return ("token", t)
        return None

    def stream(self, rid, after):
        """Server-Sent Events für die Run-Ansicht: 'run' (Run, Freigaben, Kind-Runs) bei Änderung,
        'events' (neue Ereignisse, id = letzte seq), 'end' wenn alles fertig ist. Keepalive alle 15 s."""
        if not db().execute("SELECT 1 FROM runs WHERE id=?", (rid,)).fetchone():
            raise KeyError(rid)
        if not STREAM_SLOTS.acquire(blocking=False):
            return self.err(503, "zu viele Streams")   # Client fällt auf Polling zurück
        try:
            self.send_response(200)
            for k, v in (("Content-Type", "text/event-stream; charset=utf-8"), ("Cache-Control", "no-store"),
                         ("X-Accel-Buffering", "no"), ("Connection", "close")):
                self.send_header(k, v)
            self.end_headers()
            self.close_connection = True
            last_state, gen = None, -1
            while True:
                with _changed:
                    if gen == _gen:
                        _changed.wait(15)
                    woke, gen = gen != _gen, _gen
                out = []
                run = run_row(db().execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone())
                kids = [run_row(k) for k in db().execute("SELECT * FROM runs WHERE json_extract(meta,'$.parent')=? "
                                                         "ORDER BY created DESC LIMIT 50", (rid,))]
                appr = [dict(a) for a in db().execute("SELECT * FROM approvals WHERE run=?", (rid,))]
                rows = db().execute("SELECT seq, data FROM events WHERE run=? AND seq>? ORDER BY seq LIMIT 2000",
                                    (rid, after)).fetchall()
                if rows:
                    after = rows[-1]["seq"]
                    evs = json.dumps([{"seq": r["seq"], **json.loads(r["data"])} for r in rows], ensure_ascii=False)
                    out.append(f"id: {after}\nevent: events\ndata: {evs}\n\n")
                    if len(rows) == 2000:
                        gen = -1   # Rest sofort nachschieben
                state = json.dumps({"run": run, "approvals": appr, "kids": kids}, ensure_ascii=False)
                if state != last_state:
                    out.append(f"event: run\ndata: {state}\n\n")
                    last_state = state
                done = run["status"] in DONE and all(k["status"] in DONE for k in kids) and len(rows) < 2000
                if done:
                    out.append("event: end\ndata: {}\n\n")
                if not out and not woke:
                    out.append(": keepalive\n\n")
                if out:
                    self.wfile.write("".join(out).encode())
                    self.wfile.flush()
                if done:
                    return
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        finally:
            STREAM_SLOTS.release()

    # ---------- Routing ----------
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def do_PUT(self):
        self.route("PUT")

    def do_DELETE(self):
        self.route("DELETE")

    def do_PATCH(self):
        self.route("PATCH")

    def route(self, method):
        u = urlparse(self.path)
        path = u.path
        if path == BASE:
            return self.send(302, None, headers={"Location": BASE + "/"})
        if not path.startswith(BASE + "/"):
            return self.err(404, "nicht gefunden")
        path = path[len(BASE):]
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if path == "/mcp":
            return self.mcp(method)
        try:
            if path.startswith("/api/"):
                return self.api(method, path[4:], q)
            if method in ("GET", "HEAD"):
                return self.static(path)
            return self.err(405, "Methode nicht erlaubt")
        except (ValueError, json.JSONDecodeError) as e:
            return self.err(400, str(e))
        except KeyError as e:
            return self.err(404, f"nicht gefunden: {e}")

    def static(self, path):
        rel = path.lstrip("/") or "index.html"
        f = (STATIC / rel).resolve()
        if not str(f).startswith(str(STATIC.resolve())) or not f.is_file():
            f = STATIC / "index.html"
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        self.send(200, f.read_bytes(), ctype)

    def api(self, m, p, q):
        if p == "/health":
            return self.send(200, {"ok": True})
        if p == "/auth-info" and m == "GET":
            return self.send(200, {"oidc": oidc.ENABLED, "label": oidc.LABEL, "password": oidc.PASSWORD_LOGIN})
        if p == "/login" and m == "POST":
            if not oidc.PASSWORD_LOGIN:
                return self.err(403, "Passwort-Login abgeschaltet, bitte SSO")
            return self.login()
        if p == "/oidc/login" and m == "GET" and oidc.ENABLED:
            return self.oidc_login()
        if p == "/oidc/callback" and m == "GET" and oidc.ENABLED:
            return self.oidc_callback(q)
        if p == "/logout" and m == "POST":
            return self.logout()

        if p == "/monitor" and m == "GET" and (self.cookie_session() or self.monitor_key_ok()):
            return self.send(200, monitor_data(q.get("ws")))

        who = self.auth()
        if not who:
            return self.err(401, "nicht angemeldet")
        kind, name = who
        user_only = kind == "user"
        role = role_of(name) if user_only else "token"   # Tokens: Pipeline-Rechte wie bisher, nie Admin-Routen
        if role == "viewer" and m not in ("GET", "HEAD") and p != "/me/password":
            return self.err(403, "nur Lesezugriff (Rolle viewer)")
        if admin_only(m, p) and role != "admin":
            return self.err(403, "nur für Admins")

        if p == "/whoami":
            return self.send(200, {"kind": kind, "name": name, "role": role})

        # --- Admin: Nutzer, Rollen, Konfiguration ---
        if p == "/users" and m == "GET":
            rows = db().execute("SELECT name, role, sso, created, last_login FROM users ORDER BY sso, name").fetchall()
            return self.send(200, [dict(r) for r in rows])
        mu = re.fullmatch(r"/users/([^/]{1,200})", p)
        if mu and m == "PUT":   # anlegen (lokal, mit Passwort) oder Rolle/Passwort ändern
            uname, b = unquote(mu.group(1))[:68], self.body()
            cur = db().execute("SELECT * FROM users WHERE name=?", (uname,)).fetchone()
            new_role = b.get("role", cur["role"] if cur else "dev")
            if new_role not in ROLES:
                raise ValueError("Rolle: admin, dev oder viewer")
            if cur and cur["role"] == "admin" and new_role != "admin" and admin_count() <= 1:
                raise ValueError("Der letzte Admin kann nicht herabgestuft werden")
            pw = b.get("password")
            if pw is not None and (uname.startswith("sso:") or len(str(pw)) < 12):
                raise ValueError("Passwort: mindestens 12 Zeichen, nur für lokale Nutzer")
            if not cur:
                if uname.startswith("sso:") or not pw:
                    raise ValueError("Neue lokale Nutzer brauchen ein Passwort; SSO-Nutzer entstehen beim ersten Login")
                if not NAME_RE.match(uname):
                    raise ValueError("Name: A-Z, 0-9, _.-")
                write("INSERT INTO users (name, pw, created, role, sso) VALUES (?,?,?,?,0)", (uname, hash_pw(str(pw)), time.time(), new_role))
                return self.send(201, {"name": uname})
            write("UPDATE users SET role=? WHERE name=?", (new_role, uname))
            if pw is not None:
                write("UPDATE users SET pw=? WHERE name=?", (hash_pw(str(pw)), uname))
                write("DELETE FROM sessions WHERE user=? AND user!=?", (uname, name))   # fremde Sessions beenden
            return self.send(204)
        if mu and m == "DELETE":
            uname = unquote(mu.group(1))[:68]
            if uname == name:
                raise ValueError("Sich selbst löschen geht nicht")
            if role_of(uname) == "admin" and admin_count() <= 1:
                raise ValueError("Der letzte Admin kann nicht gelöscht werden")
            write("DELETE FROM users WHERE name=?", (uname,))
            write("DELETE FROM sessions WHERE user=?", (uname,))
            return self.send(204)
        if p == "/me/password" and m == "POST" and user_only:   # eigenes Passwort, jede Rolle (auch viewer)
            b = self.body()
            r = db().execute("SELECT pw, sso FROM users WHERE name=?", (name,)).fetchone()
            if r["sso"]:
                raise ValueError("SSO-Konten ändern ihr Passwort beim Identity-Provider")
            if not check_pw(str(b.get("old", "")), r["pw"]):
                raise ValueError("Altes Passwort falsch")
            if len(str(b.get("new", ""))) < 12:
                raise ValueError("Passwort: mindestens 12 Zeichen")
            write("UPDATE users SET pw=? WHERE name=?", (hash_pw(str(b["new"])), name))
            return self.send(204)
        if p == "/config" and m == "GET":   # nur lesen: Werte kommen aus YAML/Env und sind in der UI nicht änderbar
            return self.send(200, cicd_config.entries())

        # --- Workspaces ---
        if p == "/workspaces" and m == "GET":
            out = []
            for w in db().execute("SELECT * FROM workspaces ORDER BY name='default' DESC, name"):
                jobs = []
                for j in db().execute("SELECT id, name, tags FROM jobs WHERE workspace=? ORDER BY name", (w["name"],)):
                    last = db().execute("SELECT id, status, number, created, meta FROM runs WHERE job=? ORDER BY created DESC LIMIT 1",
                                        (j["id"],)).fetchone()
                    jobs.append({"id": j["id"], "name": j["name"], "tags": json.loads(j["tags"] or "[]"),
                                 "last": ({**dict(last), "meta": json.loads(last["meta"] or "{}")} if last else None)})
                n = lambda sql: db().execute(sql, (w["name"],)).fetchone()[0]
                out.append({**dict(w), "jobs": jobs,
                            "clusters": n("SELECT COUNT(*) FROM clusters WHERE workspace=?"),
                            "secrets": db().execute("SELECT COUNT(*) FROM secrets WHERE name LIKE ?", (w["name"] + "/%",)).fetchone()[0],
                            "running": n("SELECT COUNT(*) FROM runs WHERE workspace=? AND status IN ('queued','starting','running')")})
            return self.send(200, out)
        mw = re.fullmatch(r"/workspaces/([a-z0-9][a-z0-9_-]{0,31})", p)
        if mw and user_only and m == "PUT":
            title = str(self.body().get("title") or mw.group(1))[:80]
            write("INSERT INTO workspaces VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET title=excluded.title",
                  (mw.group(1), title, time.time()))
            return self.send(204)
        if mw and user_only and m == "DELETE":
            w = mw.group(1)
            if w == "default" or db().execute("SELECT 1 FROM jobs WHERE workspace=?", (w,)).fetchone():
                raise ValueError("Nur leere Workspaces (ohne Pipelines) lassen sich löschen; default nie")
            write("DELETE FROM workspaces WHERE name=?", (w,))
            write("DELETE FROM secrets WHERE name LIKE ?", (w + "/%",))
            write("UPDATE clusters SET workspace='default' WHERE workspace=?", (w,))
            return self.send(204)

        # --- Runs ---
        if p == "/runs" and m == "GET":
            sql, conds, args = "SELECT * FROM runs", [], []
            if q.get("pipeline"):
                conds, args = conds + ["pipeline=?"], args + [q["pipeline"]]
            if q.get("ws"):
                conds, args = conds + ["workspace=?"], args + [q["ws"]]
            if q.get("parent"):
                conds, args = conds + ["json_extract(meta,'$.parent')=?"], args + [q["parent"]]
            if conds:
                sql += " WHERE " + " AND ".join(conds)
            rows = db().execute(sql + " ORDER BY created DESC LIMIT ?", (*args, min(int(q.get("limit", 50)), 200))).fetchall()
            return self.send(200, [run_row(r) for r in rows])
        if p == "/runs" and m == "POST":   # lokaler Runner meldet einen Run an
            b = self.body()
            pl = str(b.get("pipeline", "unbenannt"))[:64]
            steps = [{"name": s["name"], "needs": s.get("needs", []), "after": s.get("after", []), "image": s.get("image"), "status": "pending"}
                     for s in b.get("steps", [])][:100]
            meta = {**{k: str(v)[:200] for k, v in (b.get("meta") or {}).items()}, "by": name}
            rid = new_run(None, pl, "lokal" if kind == "token" else "ui", meta, ws_of_pipeline(pl), json.dumps(steps))
            return self.send(201, {"id": rid})
        if p == "/trigger" and m == "POST":   # Release-Pipelines: ctx.trigger("dienst", params=…)
            b = self.body()
            j = db().execute("SELECT * FROM jobs WHERE name=?", (str(b.get("job", "")),)).fetchone()
            if not j:
                raise KeyError(b.get("job"))
            params = {str(k)[:64]: str(v)[:500] for k, v in (b.get("params") or {}).items()}
            meta = {"by": name, "ref": j["ref"], "params": params}
            if re.fullmatch(r"[a-f0-9]{12}", str(b.get("parent", ""))):
                meta["parent"] = b["parent"]
            return self.send(201, {"id": new_run(j["id"], j["name"], "release" if meta.get("parent") else kind, meta, j["workspace"])})
        mt = re.fullmatch(r"/runs/([a-f0-9]{12})(/events|/stream|/cancel|/approvals|/approvals/[A-Za-z0-9_.-]{1,64})?", p)
        if mt:
            rid, sub = mt.groups()
            if sub is None and m == "GET":
                r = db().execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
                if not r:
                    raise KeyError(rid)
                return self.send(200, run_row(r))
            if sub == "/stream" and m == "GET":
                return self.stream(rid, int(self.headers.get("Last-Event-ID") or q.get("after") or 0))
            if sub == "/events" and m == "GET":
                after = int(q.get("after", 0))
                rows = db().execute("SELECT seq, data FROM events WHERE run=? AND seq>? ORDER BY seq LIMIT 2000",
                                    (rid, after)).fetchall()
                return self.send(200, [{"seq": r["seq"], **json.loads(r["data"])} for r in rows])
            if sub == "/events" and m == "POST":
                b = self.body()
                if b.get("steps"):   # Agent liefert die Steps nach dem Klonen nach
                    steps = [{"name": s["name"], "needs": s.get("needs", []), "after": s.get("after", []), "image": s.get("image"), "status": "pending"}
                             for s in b["steps"]][:100]
                    r = db().execute("SELECT meta FROM runs WHERE id=?", (rid,)).fetchone()
                    meta = {**json.loads(r["meta"] or "{}"), **{k: str(v)[:200] for k, v in (b.get("meta") or {}).items()}}
                    write("UPDATE runs SET steps=?, meta=? WHERE id=?", (json.dumps(steps), json.dumps(meta), rid))
                apply_events(rid, b.get("events", []))
                return self.send(204)
            if sub == "/approvals" and m == "GET":
                return self.send(200, [dict(a) for a in db().execute("SELECT * FROM approvals WHERE run=?", (rid,))])
            if sub and sub.startswith("/approvals/"):
                step = sub[11:]
                a = db().execute("SELECT * FROM approvals WHERE run=? AND step=?", (rid, step)).fetchone()
                if not a:
                    raise KeyError(step)
                if m == "GET":
                    return self.send(200, dict(a))
                if m == "POST" and user_only:   # Knopfdruck: nur Menschen geben frei, Tokens nie
                    ok = bool(self.body().get("ok"))
                    cur = write("UPDATE approvals SET status=?, decided=?, by=? WHERE run=? AND step=? AND status='pending'",
                                ("approved" if ok else "rejected", time.time(), name, rid, step))
                    if not cur.rowcount:
                        raise ValueError("Freigabe ist nicht mehr offen")
                    with _lock:   # Step zeigt wieder "running" statt "waiting"
                        r = db().execute("SELECT steps FROM runs WHERE id=?", (rid,)).fetchone()
                        st = [x | ({"status": "running"} if x["name"] == step and x.get("status") == "waiting" else {})
                              for x in json.loads(r["steps"] or "[]")]
                        db().execute("UPDATE runs SET steps=? WHERE id=?", (json.dumps(st), rid))
                        commit()
                    return self.send(204)
            if sub == "/cancel" and m == "POST" and user_only:
                write("UPDATE runs SET status='cancelled', finished=? WHERE id=? AND status='queued'", (time.time(), rid))
                return self.send(204)

        # --- Jobs (vom Server ausgelöste Pipelines) ---
        if p == "/jobs" and m == "GET":
            jobs = [dict(r) for r in db().execute("SELECT * FROM jobs WHERE ?='' OR workspace=? ORDER BY name",
                                                  (q.get("ws", ""), q.get("ws", "")))]
            for j in jobs:
                j["folder"], j["tags"] = j.get("folder") or "", json.loads(j.get("tags") or "[]")
                last = db().execute("SELECT * FROM runs WHERE job=? ORDER BY created DESC LIMIT 1", (j["id"],)).fetchone()
                j["last"] = run_row(last) if last else None
            return self.send(200, jobs)
        if p == "/jobs" and m == "POST" and user_only:
            b = self.body()
            jname = str(b.get("name", "")).strip()
            if not NAME_RE.match(jname) or not b.get("repo"):
                raise ValueError("Name (A-Z, 0-9, _.-) und Repository nötig")
            jid = uuid.uuid4().hex[:12]
            write("INSERT INTO jobs (id,name,repo,ref,file,created,folder,tags,workspace) VALUES (?,?,?,?,?,?,?,?,?)",
                  (jid, jname, str(b["repo"])[:500], str(b.get("ref") or "main")[:100], str(b.get("file") or "pipeline.py")[:200],
                   time.time(), clean_folder(b.get("folder")), json.dumps(clean_tags(b.get("tags"))), clean_ws(b.get("workspace"))))
            return self.send(201, {"id": jid})
        mj = re.fullmatch(r"/jobs/([a-f0-9]{12})(/trigger)?", p)
        if mj and user_only:
            jid, sub = mj.groups()
            j = db().execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
            if not j:
                raise KeyError(jid)
            if sub and m == "POST":
                params = {str(k)[:64]: str(v)[:500] for k, v in (self.body().get("params") or {}).items()}
                meta = {"by": name, "ref": j["ref"]} | ({"params": params} if params else {})
                return self.send(201, {"id": new_run(jid, j["name"], "ui", meta, j["workspace"] or "default")})
            if not sub and m == "DELETE":
                write("DELETE FROM jobs WHERE id=?", (jid,))
                return self.send(204)
            if not sub and m == "PATCH":   # Ordner, Tags, Quelle ändern (Name bleibt: Runs hängen daran)
                b = self.body()
                if not str(b.get("repo", j["repo"])).strip():
                    raise ValueError("Repository nötig")
                write("UPDATE jobs SET folder=?, tags=?, repo=?, ref=?, file=?, workspace=? WHERE id=?",
                      (clean_folder(b.get("folder", j["folder"])), json.dumps(clean_tags(b.get("tags", json.loads(j["tags"] or "[]")))),
                       str(b.get("repo", j["repo"]))[:500], str(b.get("ref") or j["ref"])[:100], str(b.get("file") or j["file"])[:200],
                       clean_ws(b.get("workspace", j["workspace"])), jid))
                write("UPDATE runs SET workspace=? WHERE job=?", (clean_ws(b.get("workspace", j["workspace"])), jid))
                return self.send(204)

        # --- Agent ---
        if p == "/agent/claim" and m == "POST" and kind == "token":
            host = str(self.body().get("host", ""))[:64]
            with _lock:
                r = db().execute("SELECT r.id, r.meta, r.workspace, j.repo, j.ref, j.file FROM runs r JOIN jobs j ON j.id=r.job "
                                 "WHERE r.status='queued' ORDER BY r.created LIMIT 1").fetchone()
                if not r:
                    commit()
                    return self.send(200, None)
                db().execute("UPDATE runs SET status='starting', agent=? WHERE id=?", (f"{name}@{host}", r["id"]))
                commit()
            return self.send(200, {"run": r["id"], "repo": r["repo"], "ref": r["ref"], "file": r["file"], "workspace": r["workspace"],
                                   "params": json.loads(r["meta"] or "{}").get("params") or {}})
        if p == "/agents" and m == "GET":
            rows = db().execute("SELECT name, created, last_used FROM tokens ORDER BY name").fetchall()
            return self.send(200, [dict(r) for r in rows])
        if p == "/tokens" and m == "POST" and user_only:
            tname = str(self.body().get("name", "")).strip()
            if not NAME_RE.match(tname):
                raise ValueError("Name: A-Z, 0-9, _.-")
            return self.send(201, {"name": tname, "token": new_token(tname)})
        mtk = re.fullmatch(r"/tokens/([A-Za-z0-9_.-]{1,64})", p)
        if mtk and m == "DELETE" and user_only:
            write("DELETE FROM tokens WHERE name=?", (mtk.group(1),))
            return self.send(204)

        # --- Build-Monitor ---
        if p == "/monitor/flags" and m == "GET":
            return self.send(200, [r["pipeline"] for r in db().execute("SELECT pipeline FROM monitor")])
        if p == "/monitor/flags" and m == "PUT" and user_only:
            b = self.body()
            pl = str(b.get("pipeline", ""))[:64]
            if not pl:
                raise ValueError("pipeline fehlt")
            write("INSERT OR IGNORE INTO monitor VALUES (?)" if b.get("on") else "DELETE FROM monitor WHERE pipeline=?", (pl,))
            return self.send(204)
        if p == "/monitor/key" and m == "POST" and user_only:   # Lesezugriff nur auf /api/monitor, für Büro-Bildschirme
            key = "mon_" + secrets.token_urlsafe(24)
            write("INSERT INTO settings VALUES ('monitor_key', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (tok_hash(key),))
            return self.send(201, {"key": key})
        if p == "/monitor/key" and m == "DELETE" and user_only:
            write("DELETE FROM settings WHERE k='monitor_key'")
            return self.send(204)

        # --- Deployments / Nomad-Cluster ---
        if p == "/deployments" and m == "GET":
            return self.send(200, deploy_view(q.get("ws")))
        if p == "/clusters" and m == "GET" and kind == "token":   # Auftrag für Agents mit --nomad
            out = []
            for c in db().execute("SELECT name, addr_secret, token_secret, workspace FROM clusters ORDER BY name"):
                jobs = sorted({(d["namespace"], d["job"]) for d in db().execute(
                    "SELECT DISTINCT namespace, job FROM deployments WHERE cluster=?", (c["name"],))})
                out.append({**dict(c), "jobs": [{"namespace": n, "job": j} for n, j in jobs]})
            return self.send(200, out)
        mc = re.fullmatch(r"/clusters/([A-Za-z0-9_.-]{1,64})(/status)?", p)
        if mc and mc.group(2) and m == "POST" and kind == "token":
            st = self.body()
            write("UPDATE clusters SET status=?, reported=?, reporter=? WHERE name=?",
                  (json.dumps(st, ensure_ascii=False)[:500000], time.time(), name, mc.group(1)))
            return self.send(204)
        if mc and not mc.group(2) and m == "PUT" and user_only:   # Cluster von Hand anlegen/ändern
            b = self.body()
            write("INSERT INTO clusters (name,addr_secret,token_secret,workspace) VALUES (?,?,?,?) ON CONFLICT(name) DO UPDATE "
                  "SET addr_secret=excluded.addr_secret, token_secret=excluded.token_secret, workspace=excluded.workspace",
                  (mc.group(1), str(b.get("addr_secret") or "NOMAD_ADDR")[:64], str(b.get("token_secret") or "")[:64],
                   clean_ws(b.get("workspace"))))
            return self.send(204)
        if mc and not mc.group(2) and m == "DELETE" and user_only:
            write("DELETE FROM clusters WHERE name=?", (mc.group(1),))
            write("DELETE FROM deployments WHERE cluster=?", (mc.group(1),))
            return self.send(204)

        # --- Secrets ---
        if p == "/secrets" and m == "GET":
            rows = db().execute("SELECT name, updated, updated_by FROM secrets ORDER BY name").fetchall()
            return self.send(200, [dict(r) for r in rows])
        # /secrets/NAME global, /secrets/ws/NAME im Workspace (gespeichert als "ws/NAME")
        ms = re.fullmatch(r"/secrets/(?:([a-z0-9][a-z0-9_-]{0,31})/)?([A-Za-z0-9_]{1,64})", p)
        if ms:
            if m == "GET" and kind == "token":   # Klartext nur für Runner, nie für die UI
                ws = ms.group(1) or q.get("ws")
                if not ws and q.get("run"):
                    r = db().execute("SELECT workspace FROM runs WHERE id=?", (q["run"],)).fetchone()
                    ws = r["workspace"] if r else None
                return self.send(200, {"name": ms.group(2), "value": secret_value(ms.group(2), ws)})
            if ms.group(1):
                clean_ws(ms.group(1))
            sname = f"{ms.group(1)}/{ms.group(2)}" if ms.group(1) else ms.group(2)
            if m == "PUT" and user_only:
                v = self.body().get("value")
                if not isinstance(v, str) or not v:
                    raise ValueError("value fehlt")
                write("INSERT INTO secrets VALUES (?,?,?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value, "
                      "updated=excluded.updated, updated_by=excluded.updated_by", (sname, enc(sname, v), time.time(), name))
                return self.send(204)
            if m == "DELETE" and user_only:
                write("DELETE FROM secrets WHERE name=?", (sname,))
                return self.send(204)

        return self.err(404 if user_only else 403, "unbekannte Route oder nicht erlaubt")

    def mcp(self, method):
        """MCP-Endpoint (Streamable HTTP, nur JSON): nur Bearer-Token, kein Cookie (kein CSRF-Weg). Details: cicd_mcp.py."""
        if method != "POST":   # kein SSE-Stream: GET/DELETE laut Spec mit 405 ablehnen
            return self.send(405, {"error": "nur POST"}, headers={"Allow": "POST"})
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host", ""):   # Schutz vor DNS-Rebinding
            return self.err(403, "fremder Origin")
        who = self.bearer()
        if not who:
            return self.send(401, {"error": "Bearer-Token nötig (Seite Agents & Tokens)"},
                             headers={"WWW-Authenticate": 'Bearer realm="cicd"'})
        try:
            msg = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1_000_000)) or b"null")
        except (ValueError, json.JSONDecodeError):
            return self.send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "kein JSON"}})
        out = MCP.handle(msg, who)
        return self.send(202) if out is None else self.send(200, out)

    def login(self):
        ip, now = self.ip(), time.time()
        fails = [t for t in _login_fail.get(ip, []) if now - t < 600]
        if len(fails) >= 10:
            return self.err(429, "zu viele Fehlversuche, später erneut")
        b = self.body()
        r = db().execute("SELECT pw FROM users WHERE name=?", (str(b.get("user", "")),)).fetchone()
        if not r or not check_pw(str(b.get("password", "")), r["pw"]) or not role_of(str(b.get("user", ""))):
            _login_fail[ip] = fails + [now]
            time.sleep(0.5)
            return self.err(401, "Benutzername oder Passwort falsch")
        _login_fail.pop(ip, None)
        write("UPDATE users SET last_login=? WHERE name=?", (time.time(), b["user"]))
        self.send(200, {"user": b["user"]}, headers={"Set-Cookie": new_session(b["user"])})

    def public_base(self):
        if oidc.PUBLIC_URL:
            return oidc.PUBLIC_URL + BASE
        proto = self.headers.get("X-Forwarded-Proto") or ("https" if SECURE_COOKIE else "http")
        return f"{proto}://{self.headers.get('Host', 'localhost')}{BASE}"

    def oidc_login(self):
        try:
            url, state = oidc.start(self.public_base() + "/api/oidc/callback")
        except Exception as e:
            return self.err(502, f"SSO nicht erreichbar: {e}")
        # Lax, weil der Rücksprung vom IdP eine Top-Level-Navigation von fremder Site ist
        flags = f"Path={BASE}/api/oidc/; HttpOnly; SameSite=Lax; Max-Age={oidc.STATE_TTL}" + ("; Secure" if SECURE_COOKIE else "")
        self.send(302, None, headers={"Location": url, "Set-Cookie": f"cicd_oidc={state}; {flags}"})

    def oidc_callback(self, q):
        m = re.search(r"(?:^|;\s*)cicd_oidc=([A-Za-z0-9_-]+)", self.headers.get("Cookie", ""))
        state = q.get("state", "")
        clear = f"cicd_oidc=; Path={BASE}/api/oidc/; Max-Age=0"
        if q.get("error"):
            return self.send(302, None, headers={"Location": BASE + "/#sso=" + q["error"][:40], "Set-Cookie": clear})
        if not m or not hmac.compare_digest(m.group(1), state) or not q.get("code"):
            return self.send(302, None, headers={"Location": BASE + "/#sso=state", "Set-Cookie": clear})
        try:
            user = oidc.finish(state, q["code"])
        except ValueError as e:
            print(f"SSO abgelehnt: {e}", flush=True)
            return self.send(302, None, headers={"Location": BASE + "/#sso=denied", "Set-Cookie": clear})
        except Exception as e:
            print(f"SSO-Fehler: {e}", flush=True)
            return self.send(302, None, headers={"Location": BASE + "/#sso=error", "Set-Cookie": clear})
        print(f"SSO-Login: {user}", flush=True)
        # Konto beim ersten Login anlegen (Rolle aus oidc.default_role), danach vergibt ein Admin die Rolle in der UI
        write("INSERT INTO users (name, pw, created, role, sso) VALUES (?, '', ?, ?, 1) ON CONFLICT(name) DO NOTHING",
              (user, time.time(), SSO_DEFAULT_ROLE))
        write("UPDATE users SET last_login=? WHERE name=?", (time.time(), user))
        # Handler.send kennt nur einen Wert je Header; zwei Set-Cookie daher von Hand
        self.send_response(302)
        self.send_header("Location", BASE + "/")
        self.send_header("Set-Cookie", new_session(user))
        self.send_header("Set-Cookie", clear)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def logout(self):
        m = re.search(r"cicd_session=([A-Za-z0-9_-]+)", self.headers.get("Cookie", ""))
        if m:
            write("DELETE FROM sessions WHERE id=?", (m.group(1),))
        self.send(204, headers={"Set-Cookie": f"cicd_session=; Path={BASE}/; Max-Age=0"})


MCP = mcp_mod.Mcp(sys.modules[__name__])


def main(argv):
    init_db()
    cmd = argv[1] if len(argv) > 1 else "serve"
    if cmd == "serve":
        master_key()
        migrate_secrets()
        bootstrap_agent_token()
        port = int(os.environ.get("PORT", 8000))
        srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        srv.daemon_threads = True
        print(f"cicd-Server auf :{port}{BASE}/ (Daten: {DATA})", flush=True)
        srv.serve_forever()
    elif cmd == "rotate-key" and len(argv) == 3:
        master_key()
        rotate_key(argv[2])
    elif cmd == "adduser" and len(argv) in (3, 4) and (len(argv) == 3 or argv[3] in ROLES):
        pw = sys.stdin.readline().rstrip("\n")
        if len(pw) < 12:
            sys.exit("Passwort: mindestens 12 Zeichen")
        role = argv[3] if len(argv) == 4 else "admin"   # CLI = Zugriff auf den Server, daher Admin als Standard
        write("INSERT INTO users (name, pw, created, role, sso) VALUES (?,?,?,?,0) ON CONFLICT(name) DO UPDATE "
              "SET pw=excluded.pw, role=excluded.role", (argv[2], hash_pw(pw), time.time(), role))
        print(f"Nutzer {argv[2]} gespeichert (Rolle {role})")
    elif cmd == "setsecret" and len(argv) == 3 and re.fullmatch(r"[A-Za-z0-9_]{1,64}", argv[2]):
        master_key()   # Wert auf stdin, nicht in argv (ps, Shell-History)
        v = sys.stdin.readline().rstrip("\n")
        write("INSERT INTO secrets VALUES (?,?,?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value, "
              "updated=excluded.updated, updated_by=excluded.updated_by", (argv[2], enc(argv[2], v), time.time(), "cli"))
        print(f"Secret {argv[2]} gespeichert")
    elif cmd == "config":
        print(cicd_config.describe())
    elif cmd == "token" and len(argv) == 3:
        print(new_token(argv[2]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
