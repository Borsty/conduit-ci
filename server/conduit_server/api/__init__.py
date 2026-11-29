"""REST routes, one module per area. Importing this package registers every route with ``conduit_server.web``."""
from .. import web
from ..mcp import Mcp
from . import admin, agents, auth, home, idp, jobs, monitor, nomad, prometheus, runs, secrets, workspaces  # noqa: F401  (registration)

web.Handler.mcp = Mcp()
