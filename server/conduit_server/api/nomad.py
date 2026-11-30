"""Deployments and Nomad clusters. Agents started with --nomad fetch the cluster list and report live status."""
import json
import re
import time

from .. import runs, views
from ..inputs import clean_ws
from ..store import one, write
from ..settings import VERIFY_TIMEOUT
from ..web import route

CLUSTER = "/clusters/(?P<name>[A-Za-z0-9_.-]{1,64})"
PROP_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")
MAX_STATUS = 500_000


def clean_props(v) -> str:
    """Cluster properties: a dict or ``key=value`` lines (``#`` comments). Not secret: shown in the UI and logs."""
    if isinstance(v, str):
        d = {}
        for line in v.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            k, sep, val = line.partition("=")
            if not sep:
                raise ValueError(f"property line {line[:40]!r}: key=value expected")
            d[k.strip()] = val.strip()
        v = d
    v = v or {}
    if not isinstance(v, dict) or len(v) > 100:
        raise ValueError("properties: at most 100 key=value pairs")
    for k, val in v.items():
        if not PROP_KEY.match(str(k)):
            raise ValueError(f"property {k!r}: letters, digits, _ . - (not starting with a digit)")
        if len(str(val)) > 2000:
            raise ValueError(f"property {k}: value longer than 2000 characters")
    return json.dumps({str(k): str(val) for k, val in v.items()}, ensure_ascii=False)


@route("GET", "/deployments")
def deployments(req):
    return views.deployments(req.q.get("ws"))


@route("GET", "/clusters", by="token")
def clusters(req):
    return views.cluster_jobs()


@route("GET", CLUSTER + "/config", by="token")
def cluster_config(req, name):
    """The deploy target of ``kit.nomad_deploy(cluster=name)``: only a cluster configured in the run's workspace."""
    run = one("SELECT workspace FROM runs WHERE id=?", (req.q.get("run", ""),))
    if not run:
        raise ValueError("run= required: clusters are looked up in the workspace of the run")
    ws = run["workspace"] or "default"
    c = one("SELECT name, addr_secret, token_secret, workspace, props FROM clusters WHERE name=?", (name,))
    if not c or (c["workspace"] or "default") != ws:
        raise ValueError(f"no Nomad cluster {name!r} in workspace {ws!r}: add it on the Deployments page (+ Cluster)")
    return {**dict(c), "props": json.loads(c["props"] or "{}")}


@route("POST", CLUSTER + "/status", by="token")
def report_status(req, name):
    b = req.body()
    write("UPDATE clusters SET status=?, reported=?, reporter=? WHERE name=?",
          (json.dumps(b, ensure_ascii=False)[:MAX_STATUS], time.time(), req.name, name))
    if isinstance(b, dict):
        runs.verify_deploys(name, b, req.name, VERIFY_TIMEOUT)


@route("PUT", CLUSTER, by="user")
def save_cluster(req, name):
    b = req.body()
    write("INSERT INTO clusters (name,addr_secret,token_secret,workspace,props) VALUES (?,?,?,?,?) ON CONFLICT(name) "
          "DO UPDATE SET addr_secret=excluded.addr_secret, token_secret=excluded.token_secret, workspace=excluded.workspace, "
          "props=excluded.props",
          (name, str(b.get("addr_secret") or "NOMAD_ADDR")[:64], str(b.get("token_secret") or "")[:64],
           clean_ws(b.get("workspace")), clean_props(b.get("props"))))


@route("DELETE", CLUSTER, by="user")
def delete_cluster(req, name):
    write("DELETE FROM clusters WHERE name=?", (name,))
    write("DELETE FROM deployments WHERE cluster=?", (name,))
