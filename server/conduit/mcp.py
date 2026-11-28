"""Eingebauter MCP-Server (Model Context Protocol, Transport „Streamable HTTP“, nur JSON-Antworten, kein SSE).

Endpoint: POST {BASE}/mcp, Auth: ``Authorization: Bearer <API-Token>`` (dieselben Tokens wie Agents, Seite „Agents & Tokens“).
Grenzen (bewusst): keine Secret-Werte (nur Namen), keine Freigaben (Knopfdruck bleibt beim Menschen),
nichts anlegen/löschen. Schreiben nur: Pipeline starten, wartenden Run abbrechen.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlparse

from . import views
from .inputs import clean_params, clean_ws
from .runs import cancel_queued, new_run
from .settings import BASE
from .store import db, run_row
from .web import Reply

MAX_MESSAGE = 1_000_000

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
RUN_RE = re.compile(r"[a-f0-9]{12}")


def _obj(props: dict, required=()) -> dict:
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


S_WS = {"type": "string", "description": "Workspace-Name (z. B. shop); leer = alle"}
S_RUN = {"type": "string", "description": "Run-ID (12 Hex-Zeichen)"}

TOOLS = [
    ("list_workspaces", "Workspaces mit ihren Pipelines, letztem Status, Anzahl laufender Runs.", _obj({}), True),
    ("list_pipelines", "Pipelines (Jobs) mit Quelle, Ordner, Tags und letztem Run.", _obj({"workspace": S_WS}), True),
    ("list_runs", "Letzte Runs, neueste zuerst. Filter optional.",
     _obj({"workspace": S_WS, "pipeline": {"type": "string"},
           "status": {"type": "string", "enum": ["queued", "starting", "running", "success", "failed", "cancelled"]},
           "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}}), True),
    ("get_run", "Ein Run: Steps mit Status, Meta (Commit, Parameter, Weg der Entscheidungsmatrix), offene Freigaben, "
                "ausgelöste Kind-Runs und die Ergebnis-Widgets (Tests, Snyk, Apidog …).", _obj({"run": S_RUN}, ["run"]), True),
    ("get_run_log", "Log eines Runs (Secrets sind schon beim Melden maskiert). Optional nur ein Step, sonst die letzten Zeilen.",
     _obj({"run": S_RUN, "step": {"type": "string"},
           "tail": {"type": "integer", "minimum": 1, "maximum": 2000, "default": 200}}, ["run"]), True),
    ("list_deployments", "Gebaute Images und je Nomad-Cluster den Live-Zustand und die letzten CI-Deploys.",
     _obj({"workspace": S_WS}), True),
    ("list_secrets", "Nur die NAMEN der Secrets (global und je Workspace), nie Werte.", _obj({"workspace": S_WS}), True),
    ("trigger_pipeline", "Startet eine Pipeline (wird von einem Agent abgeholt). params landen in ctx.params, z. B. "
                         "{\"issue_type\": \"bug\", \"severity\": \"minor\", \"points\": \"2\"} für die Entscheidungsmatrix.",
     _obj({"pipeline": {"type": "string"}, "params": {"type": "object", "additionalProperties": {"type": "string"}}},
          ["pipeline"]), False),
    ("cancel_run", "Bricht einen Run ab, der noch in der Warteschlange steht (laufende nicht).", _obj({"run": S_RUN}, ["run"]), False),
]


class Mcp:
    # ---------- HTTP ----------
    def http(self, req) -> Reply:
        """POST only, Bearer token only, no cookie (so no CSRF path). GET/DELETE get 405: no SSE stream."""
        if req.method != "POST":
            return Reply(405, {"error": "nur POST"}, [("Allow", "POST")])
        origin = req.headers.get("Origin")
        if origin and urlparse(origin).netloc != req.headers.get("Host", ""):   # DNS rebinding protection
            return Reply(403, {"error": "fremder Origin"})
        who = req.bearer()
        if not who:
            return Reply(401, {"error": "Bearer-Token nötig (Seite Agents & Tokens)"},
                         [("WWW-Authenticate", 'Bearer realm="cicd"')])
        try:
            n = min(int(req.headers.get("Content-Length") or 0), MAX_MESSAGE)
            msg = json.loads(req.handler.rfile.read(n) or b"null")
        except (ValueError, json.JSONDecodeError):
            return Reply(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "kein JSON"}})
        out = self.handle(msg, who)
        return Reply(202) if out is None else Reply(200, out)

    # ---------- JSON-RPC ----------
    def handle(self, msg, who: str):
        """Eine Nachricht oder ein Batch; gibt die Antwort zurück (None bei reinen Notifications)."""
        if isinstance(msg, list):
            out = [r for r in (self._one(m, who) for m in msg) if r is not None]
            return out or None
        return self._one(msg, who)

    def _one(self, m, who):
        if not isinstance(m, dict) or m.get("jsonrpc") != "2.0" or "method" not in m:
            return self._err(m.get("id") if isinstance(m, dict) else None, -32600, "ungültige Anfrage")
        mid, method, params = m.get("id"), m["method"], m.get("params") or {}
        if "id" not in m:   # Notification (initialized, cancelled …)
            return None
        try:
            if method == "initialize":
                v = params.get("protocolVersion")
                return self._ok(mid, {
                    "protocolVersion": v if v in PROTOCOLS else PROTOCOLS[0],
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "cicd", "title": "Conduit CI (sjandt.de/CICD)", "version": "1.0"},
                    "instructions": "CI/CD-Server: Pipelines in Python, Runs auf Agents, Workspaces je App. "
                                    "Lesen frei; trigger_pipeline startet echte Builds und Deploys. "
                                    "Freigaben (Knopfdruck) kann nur ein Mensch in der Web-UI erteilen."})
            if method == "ping":
                return self._ok(mid, {})
            if method == "tools/list":
                return self._ok(mid, {"tools": [
                    {"name": n, "description": d, "inputSchema": s,
                     "annotations": {"readOnlyHint": ro, "destructiveHint": False, "openWorldHint": False}}
                    for n, d, s, ro in TOOLS]})
            if method == "tools/call":
                name, args = params.get("name"), params.get("arguments") or {}
                fn = getattr(self, "t_" + str(name), None)
                if not fn or name not in {t[0] for t in TOOLS}:
                    return self._err(mid, -32602, f"unbekanntes Tool {name!r}")
                try:
                    res = fn(args, who)
                except (ValueError, KeyError) as e:
                    return self._ok(mid, {"content": [{"type": "text", "text": f"Fehler: {e}"}], "isError": True})
                return self._ok(mid, {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, default=str)}],
                                      "structuredContent": res if isinstance(res, dict) else {"items": res}})
            return self._err(mid, -32601, f"Methode {method!r} gibt es nicht")
        except Exception as e:   # nie den Server-Thread verlieren
            return self._err(mid, -32603, f"{type(e).__name__}: {e}")

    @staticmethod
    def _ok(mid, result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    @staticmethod
    def _err(mid, code, msg):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": msg}}

    # ---------- Hilfen ----------
    def _ws(self, a):
        w = str(a.get("workspace") or "")
        return clean_ws(w) if w else ""

    def _run(self, a):
        rid = str(a.get("run", ""))
        if not RUN_RE.fullmatch(rid):
            raise ValueError("run: 12 Hex-Zeichen")
        r = db().execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
        if not r:
            raise KeyError(f"Run {rid} gibt es nicht")
        return run_row(r)

    @staticmethod
    def _short(r):
        meta = r["meta"]
        return {"id": r["id"], "pipeline": r["pipeline"], "number": r["number"], "status": r["status"], "source": r["source"],
                "workspace": r.get("workspace"), "created": r["created"],
                "duration": round(r["finished"] - r["started"], 1) if r.get("finished") and r.get("started") else None,
                **{k: meta[k] for k in ("by", "branch", "commit", "message", "route", "parent", "params") if meta.get(k)}}

    # ---------- Tools ----------
    def t_list_workspaces(self, a, who):
        out = []
        for w in db().execute("SELECT * FROM workspaces ORDER BY name='default' DESC, name"):
            jobs = []
            for j in db().execute("SELECT id, name FROM jobs WHERE workspace=? ORDER BY name", (w["name"],)):
                last = db().execute("SELECT status FROM runs WHERE job=? ORDER BY created DESC LIMIT 1", (j["id"],)).fetchone()
                jobs.append({"pipeline": j["name"], "last_status": last["status"] if last else None})
            running = db().execute("SELECT COUNT(*) FROM runs WHERE workspace=? AND status IN ('queued','starting','running')",
                                   (w["name"],)).fetchone()[0]
            out.append({"name": w["name"], "title": w["title"], "pipelines": jobs, "active_runs": running})
        return {"workspaces": out}

    def t_list_pipelines(self, a, who):
        ws, out = self._ws(a), []
        for j in db().execute("SELECT * FROM jobs WHERE ?='' OR workspace=? ORDER BY name", (ws, ws)):
            last = db().execute("SELECT * FROM runs WHERE job=? ORDER BY created DESC LIMIT 1", (j["id"],)).fetchone()
            out.append({"name": j["name"], "workspace": j["workspace"], "repo": j["repo"], "ref": j["ref"], "file": j["file"],
                        "folder": j["folder"] or "", "tags": json.loads(j["tags"] or "[]"),
                        "last_run": self._short(run_row(last)) if last else None})
        return {"pipelines": out}

    def t_list_runs(self, a, who):
        conds, args = [], []
        for col, v in (("workspace", self._ws(a)), ("pipeline", a.get("pipeline")), ("status", a.get("status"))):
            if v:
                conds.append(f"{col}=?")
                args.append(str(v))
        sql = "SELECT * FROM runs" + (" WHERE " + " AND ".join(conds) if conds else "") + " ORDER BY created DESC LIMIT ?"
        rows = db().execute(sql, (*args, max(1, min(int(a.get("limit") or 20), 100)))).fetchall()
        return {"runs": [self._short(run_row(r)) for r in rows]}

    def t_get_run(self, a, who):
        r = self._run(a)
        widgets = [json.loads(e["data"]) for e in db().execute(
            "SELECT data FROM events WHERE run=? AND kind='ui' ORDER BY seq LIMIT 200", (r["id"],))]
        children = [self._short(run_row(c)) for c in db().execute(
            "SELECT * FROM runs WHERE json_extract(meta,'$.parent')=? ORDER BY created", (r["id"],))]
        approvals = [dict(x) for x in db().execute("SELECT step, status, message, asked, decided, by FROM approvals WHERE run=?",
                                                   (r["id"],))]
        return {**self._short(r), "agent": r.get("agent"), "meta": r["meta"],
                "steps": [{k: s.get(k) for k in ("name", "status", "duration", "needs", "after", "image", "reason") if s.get(k) is not None}
                          for s in r["steps"]],
                "approvals": approvals, "children": children, "results": widgets,
                "web": f"{BASE}/#/runs/{r['id']}"}

    def t_get_run_log(self, a, who):
        r = self._run(a)
        tail = max(1, min(int(a.get("tail") or 200), 2000))
        step = a.get("step")
        rows = db().execute(
            "SELECT data FROM (SELECT seq, data FROM events WHERE run=? AND kind IN ('log','step_end') "
            + ("AND step=? " if step else "") + "ORDER BY seq DESC LIMIT ?) ORDER BY seq",
            (r["id"], step, tail) if step else (r["id"], tail)).fetchall()
        lines = []
        for x in rows:
            e = json.loads(x["data"])
            if e.get("kind") == "step_end":
                lines.append(f"■ {e.get('step')}: {e.get('status')}" + (f" ({e['reason']})" if e.get("reason") else ""))
            else:
                lines.append(f"{e.get('step', '')} │ {e.get('text', '')}")
        return {"run": r["id"], "status": r["status"], "step": step, "lines": len(lines), "log": "\n".join(lines)}

    def t_list_deployments(self, a, who):
        return views.deployments(self._ws(a))

    def t_list_secrets(self, a, who):
        ws = self._ws(a)
        out = []
        for s in db().execute("SELECT name, updated, updated_by FROM secrets ORDER BY name"):
            scope, _, n = s["name"].rpartition("/")
            if ws and scope not in ("", ws):
                continue
            out.append({"name": n, "scope": scope or "global", "updated": s["updated"], "updated_by": s["updated_by"]})
        return {"secrets": out, "note": "Werte sind über MCP nie lesbar."}

    def t_trigger_pipeline(self, a, who):
        j = db().execute("SELECT * FROM jobs WHERE name=?", (str(a.get("pipeline", "")),)).fetchone()
        if not j:
            raise KeyError(f"Pipeline {a.get('pipeline')!r} gibt es nicht (list_pipelines)")
        params = clean_params(a.get("params"))
        meta = {"by": f"{who} (MCP)", "ref": j["ref"]} | ({"params": params} if params else {})
        rid = new_run(j["id"], j["name"], "mcp", meta, j["workspace"] or "default")
        return {"run": rid, "pipeline": j["name"], "status": "queued", "web": f"{BASE}/#/runs/{rid}",
                "hint": "Fortschritt mit get_run abfragen."}

    def t_cancel_run(self, a, who):
        r = self._run(a)
        cur = cancel_queued(r["id"])
        if not cur.rowcount:
            raise ValueError(f"Run ist {r['status']}, abbrechen geht nur in der Warteschlange")
        return {"run": r["id"], "status": "cancelled"}
