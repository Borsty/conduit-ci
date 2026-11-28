"""Deployments and Nomad clusters. Agents started with --nomad fetch the cluster list and report live status."""
import json
import time

from .. import runs, views
from ..inputs import clean_ws
from ..store import write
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
