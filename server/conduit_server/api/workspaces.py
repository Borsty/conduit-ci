"""Workspaces group pipelines, clusters and secrets. They are defined in the config (``workspaces``), not here."""
from .. import views
from ..web import route

@route("GET", "/workspaces")
def list_workspaces(req):
    return views.workspaces()
