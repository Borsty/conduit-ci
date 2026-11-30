"""Nomad provider: each agent is a dispatched instance of a parameterized batch job
(``deploy/nomad/conduit-agent-ondemand.nomad.hcl``). The agent runs with ``--idle`` and ends itself, which completes
its batch job; nothing is ever stopped, so scaling down can never kill a build (lowering a service job's ``count``
would let Nomad pick any allocation, busy or not).

Options: ``addr`` (default ``$NOMAD_ADDR`` or ``http://127.0.0.1:4646``), ``job`` (default ``conduit-agent-ondemand``),
``namespace`` (default ``default``), ``token_env`` (variable holding the Nomad token, default ``NOMAD_TOKEN``; needs
``list-jobs``, ``read-job`` and ``dispatch-job``: ``deploy/nomad/acl/conduit-provision.policy.hcl``) or ``token_file``. ``idle`` and ``parallel`` are set in the job file, not here:
``--opt parallel=`` must match its ``-var parallel`` so the provisioner counts capacity right.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

from . import Provider

LIVE = ("pending", "running")


class NomadProvider(Provider):
    def _api(self, method, path, body=None, **q):
        o = self.options
        addr = (o.get("addr") or os.environ.get("NOMAD_ADDR") or "http://127.0.0.1:4646").rstrip("/")
        q = {"namespace": o.get("namespace", "default"), **q}
        token = os.environ.get(o.get("token_env", "NOMAD_TOKEN"), "")
        if not token and o.get("token_file") and os.path.exists(o["token_file"]):
            with open(o["token_file"]) as f:
                token = f.read().strip()
        req = urllib.request.Request(f"{addr}{path}?{urllib.parse.urlencode(q)}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"X-Nomad-Token": token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Nomad {method} {path}: HTTP {e.code} {e.read().decode(errors='replace').strip()[:300]}")

    @property
    def job(self) -> str:
        return self.options.get("job", "conduit-agent-ondemand")

    def alive(self) -> int:
        """Dispatched instances not yet finished (booting ones count: pending)."""
        kids = self._api("GET", "/v1/jobs", prefix=self.job + "/dispatch-") or []
        return sum(1 for j in kids if j.get("Status") in LIVE)

    def launch(self, count: int) -> list[str]:
        ids = []
        for _ in range(count):
            r = self._api("POST", f"/v1/job/{urllib.parse.quote(self.job)}/dispatch", {"Meta": {}})
            ids.append(r["DispatchedJobID"].rsplit("/", 1)[-1])
        return ids
