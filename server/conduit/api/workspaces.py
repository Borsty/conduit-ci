"""Workspaces group pipelines, clusters and secrets."""
import time

from .. import views
from ..store import one, write
from ..web import route

WS = "(?P<ws>[a-z0-9][a-z0-9_-]{0,31})"


@route("GET", "/workspaces")
def list_workspaces(req):
    return views.workspaces()


@route("PUT", f"/workspaces/{WS}", role="admin", by="user")
def save_workspace(req, ws):
    title = str(req.body().get("title") or ws)[:80]
    write("INSERT INTO workspaces VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET title=excluded.title",
          (ws, title, time.time()))


@route("DELETE", f"/workspaces/{WS}", role="admin", by="user")
def delete_workspace(req, ws):
    if ws == "default" or one("SELECT 1 FROM jobs WHERE workspace=?", (ws,)):
        raise ValueError("only empty workspaces (without pipelines) can be deleted; never default")
    write("DELETE FROM workspaces WHERE name=?", (ws,))
    write("DELETE FROM secrets WHERE name LIKE ?", (ws + "/%",))
    write("UPDATE clusters SET workspace='default' WHERE workspace=?", (ws,))
