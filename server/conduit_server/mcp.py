"""Built-in MCP server (Model Context Protocol, "Streamable HTTP" transport, JSON responses only, no SSE).

Endpoint: POST {BASE}/mcp, Auth: ``Authorization: Bearer <API-Token>`` (the same tokens as agents, page "Agents & Tokens").
Limits (deliberate): no secret values (names only), no approvals (the button stays with a human),
nothing is created or deleted. The only writes: start a pipeline, cancel or abort a run.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlparse

from . import views
from .accounts import scope_allows
from .inputs import clean_params, clean_ws
from .runs import cancel, new_run
from .settings import BASE
from .store import db, run_row
from .web import Reply

MAX_MESSAGE = 1_000_000

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
RUN_RE = re.compile(r"[a-f0-9]{12}")


def _obj(props: dict, required=()) -> dict:
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


S_WS = {"type": "string", "description": "workspace name (e.g. shop); empty = all"}
S_RUN = {"type": "string", "description": "run ID (12 hex characters)"}

TOOLS = [
    ("list_workspaces", "Workspaces with their pipelines, last status and number of running runs.", _obj({}), True),
    ("list_pipelines", "Pipelines (jobs) with source, folder, tags and last run.", _obj({"workspace": S_WS}), True),
    ("list_runs", "Recent runs, newest first. Filters are optional.",
     _obj({"workspace": S_WS, "pipeline": {"type": "string"},
           "status": {"type": "string", "enum": ["queued", "starting", "running", "success", "failed", "cancelled"]},
           "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}}), True),
    ("get_run", "One run: steps with status, meta (commit, parameters, decision-matrix route), pending approvals, "
                "triggered child runs and the result widgets (tests, Snyk, Apidog …).", _obj({"run": S_RUN}, ["run"]), True),
    ("get_run_log", "Log of a run (secrets are already masked when reported). Optionally one step only, otherwise the last lines.",
     _obj({"run": S_RUN, "step": {"type": "string"},
           "tail": {"type": "integer", "minimum": 1, "maximum": 2000, "default": 200}}, ["run"]), True),
    ("list_deployments", "Built images and, per Nomad cluster, the live state and the latest CI deploys.",
     _obj({"workspace": S_WS}), True),
    ("list_secrets", "Only the NAMES of the secrets (global and per workspace), never values.", _obj({"workspace": S_WS}), True),
    ("trigger_pipeline", "Starts a pipeline (an agent picks it up). params end up in ctx.params, e.g. "
                         "{\"issue_type\": \"bug\", \"severity\": \"minor\", \"points\": \"2\"} for the decision matrix.",
     _obj({"pipeline": {"type": "string"}, "params": {"type": "object", "additionalProperties": {"type": "string"}}},
          ["pipeline"]), False),
    ("cancel_run", "Cancels a queued run or aborts a running one (the agent stops its containers).", _obj({"run": S_RUN}, ["run"]), False),
]


class Mcp:
    # ---------- HTTP ----------
    def http(self, req) -> Reply:
        """POST only, Bearer token only, no cookie (so no CSRF path). GET/DELETE get 405: no SSE stream."""
        if req.method != "POST":
            return Reply(405, {"error": "POST only"}, [("Allow", "POST")])
        origin = req.headers.get("Origin")
        if origin and urlparse(origin).netloc != req.headers.get("Host", ""):   # DNS rebinding protection
            return Reply(403, {"error": "foreign origin"})
        who = req.bearer()
        if not who:
            return Reply(401, {"error": "bearer token required (page Agents & Tokens)"},
                         [("WWW-Authenticate", 'Bearer realm="conduit"')])
        try:
            n = min(int(req.headers.get("Content-Length") or 0), MAX_MESSAGE)
            msg = json.loads(req.handler.rfile.read(n) or b"null")
        except (ValueError, json.JSONDecodeError):
            return Reply(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "not JSON"}})
        out = self.handle(msg, who, req.trigger)
        return Reply(202) if out is None else Reply(200, out)

    # ---------- JSON-RPC ----------
    def handle(self, msg, who: str, trigger: str = "-"):
        """One message or a batch; returns the response (None for notifications only)."""
        if isinstance(msg, list):
            out = [r for r in (self._one(m, who, trigger) for m in msg) if r is not None]
            return out or None
        return self._one(msg, who, trigger)

    def _one(self, m, who, trigger="-"):
        if not isinstance(m, dict) or m.get("jsonrpc") != "2.0" or "method" not in m:
            return self._err(m.get("id") if isinstance(m, dict) else None, -32600, "invalid request")
        mid, method, params = m.get("id"), m["method"], m.get("params") or {}
        if "id" not in m:   # Notification (initialized, cancelled …)
            return None
        try:
            if method == "initialize":
                v = params.get("protocolVersion")
                return self._ok(mid, {
                    "protocolVersion": v if v in PROTOCOLS else PROTOCOLS[0],
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "conduit", "title": "Conduit CI", "version": "1.0"},
                    "instructions": "CI/CD server: pipelines in Python, runs on agents, one workspace per app. "
                                    "Reading is free; trigger_pipeline starts real builds and deploys. "
                                    "Approvals (button press) can only be given by a human in the web UI."})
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
                    return self._err(mid, -32602, f"unknown tool {name!r}")
                try:
                    res = fn(args, who, trigger) if name == "trigger_pipeline" else fn(args, who)
                except (ValueError, KeyError) as e:
                    return self._ok(mid, {"content": [{"type": "text", "text": f"error: {e}"}], "isError": True})
                return self._ok(mid, {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, default=str)}],
                                      "structuredContent": res if isinstance(res, dict) else {"items": res}})
            return self._err(mid, -32601, f"method {method!r} does not exist")
        except Exception as e:   # never lose the server thread
            return self._err(mid, -32603, f"{type(e).__name__}: {e}")

    @staticmethod
    def _ok(mid, result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    @staticmethod
    def _err(mid, code, msg):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": msg}}

    # ---------- Helpers ----------
    def _ws(self, a):
        w = str(a.get("workspace") or "")
        return clean_ws(w) if w else ""

    def _run(self, a):
        rid = str(a.get("run", ""))
        if not RUN_RE.fullmatch(rid):
            raise ValueError("run: 12 hex characters")
        r = db().execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
        if not r:
            raise KeyError(f"run {rid} does not exist")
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
        for s in db().execute("SELECT name, type, updated, updated_by FROM secrets ORDER BY name"):
            scope, _, n = s["name"].rpartition("/")
            if ws and scope not in ("", ws):
                continue
            out.append({"name": n, "scope": scope or "global", "type": s["type"] or "text", "updated": s["updated"], "updated_by": s["updated_by"]})
        return {"secrets": out, "note": "Values are never readable through MCP."}

    def t_trigger_pipeline(self, a, who, trigger="-"):
        j = db().execute("SELECT * FROM jobs WHERE name=?", (str(a.get("pipeline", "")),)).fetchone()
        if not j:
            raise KeyError(f"Pipeline {a.get('pipeline')!r} does not exist (list_pipelines)")
        if not scope_allows(trigger, j["name"]):
            raise ValueError(f"this token may not start {j['name']!r} (trigger scope {trigger}; "
                             "an admin sets it on the page Agents & Tokens)")
        params = clean_params(a.get("params"))
        meta = {"by": f"{who} (MCP)", "ref": j["ref"]} | ({"params": params} if params else {})
        rid = new_run(j["id"], j["name"], "mcp", meta, j["workspace"] or "default")
        return {"run": rid, "pipeline": j["name"], "status": "queued", "web": f"{BASE}/#/runs/{rid}",
                "hint": "Check progress with get_run."}

    def t_cancel_run(self, a, who):
        r = self._run(a)
        res = cancel(r["id"], f"{who} (MCP)")
        if not res:
            raise ValueError(f"run is {r['status']}, it is already finished")
        return {"run": r["id"], "status": res}
