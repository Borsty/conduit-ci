"""Conduit CI server package.

Importing the package loads the YAML configuration into ``os.environ`` first (environment still wins), so every
submodule can read its settings at import time. Layout:

    settings   values read from the environment (paths, cookie flags, limits, roles)
    store      SQLite connection, schema, migrations, write lock, change notification
    vault      master key, AES-GCM encryption of secrets, secret lookup
    accounts   passwords, sessions, API tokens, roles
    runs       run creation, event ingestion, SSE frames
    retention  cleanup policy for old runs, archive to a directory or S3
    views      read models for the monitor, deployments and workspaces pages
    web        HTTP handler and router
    api/*      routes, one module per area (auth, admin, workspaces, runs, jobs, agents, monitor, nomad, secrets, home, idp, prometheus)
    oidc, mcp  single sign-on and the MCP endpoint
"""
from . import config

config.load()
