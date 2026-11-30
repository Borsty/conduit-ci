"""Deployments and Nomad clusters. Agents started with --nomad fetch the cluster list and report live status."""
import json
import time

from .. import runs, views
from ..inputs import clean_ws
from ..store import one, write
from ..settings import VERIFY_TIMEOUT
from ..web import route

CLUSTER = "/clusters/(?P<name>[A-Za-z0-9_.-]{1,64})"
MAX_STATUS = 500_000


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
    c = one("SELECT name, addr_secret, token_secret, workspace FROM clusters WHERE name=?", (name,))
    if not c or (c["workspace"] or "default") != ws:
        raise ValueError(f"no Nomad cluster {name!r} in workspace {ws!r}: add it on the Deployments page (+ Cluster)")
    return dict(c)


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
    write("INSERT INTO clusters (name,addr_secret,token_secret,workspace) VALUES (?,?,?,?) ON CONFLICT(name) DO UPDATE "
          "SET addr_secret=excluded.addr_secret, token_secret=excluded.token_secret, workspace=excluded.workspace",
          (name, str(b.get("addr_secret") or "NOMAD_ADDR")[:64], str(b.get("token_secret") or "")[:64],
           clean_ws(b.get("workspace"))))


@route("DELETE", CLUSTER, by="user")
def delete_cluster(req, name):
    write("DELETE FROM clusters WHERE name=?", (name,))
    write("DELETE FROM deployments WHERE cluster=?", (name,))
