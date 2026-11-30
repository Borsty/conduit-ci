"""Build agents on demand, dispatched by the server itself (no separate provisioner process).

With ``CONDUIT_ONDEMAND_NOMAD`` (Nomad address) set, a thread checks the queue every ``CONDUIT_ONDEMAND_INTERVAL``
seconds and, when runs wait beyond the free capacity of the live instances, dispatches the parameterized job
``deploy/nomad/conduit-agent-ondemand.nomad.hcl``, up to ``CONDUIT_ONDEMAND_MAX`` instances. Each instance runs
``agent --idle`` and ends itself; nothing is stopped from here, so a server restart never kills a build.
Same logic and Nomad calls as ``python -m conduit provision --provider nomad`` (``conduit.provision``), which stays for
Docker/EC2 or a provisioner outside the server.
Nomad token (``list-jobs``, ``read-job``, ``dispatch-job``: ``deploy/nomad/acl/conduit-provision.policy.hcl``):
``CONDUIT_ONDEMAND_NOMAD_TOKEN`` or ``CONDUIT_ONDEMAND_NOMAD_TOKEN_FILE``.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

from .runs import queue_counts

state = {"alive": None, "error": "", "checked": 0.0, "dispatched": 0}   # last round, for the log/admin


def _sdk():
    """conduit.provision from the image (/app/conduit) or, in a checkout, from ../sdk."""
    try:
        import conduit.provision  # noqa: F401
    except ImportError:
        sdk = Path(__file__).resolve().parents[2] / "sdk"
        if (sdk / "conduit").is_dir():
            sys.path.append(str(sdk))
    from conduit.provision import wanted
    from conduit.provision.nomad import NomadProvider
    return wanted, NomadProvider


def provider():
    _, NomadProvider = _sdk()
    e = os.environ
    opts = {"addr": e["CONDUIT_ONDEMAND_NOMAD"], "job": e.get("CONDUIT_ONDEMAND_JOB") or "conduit-agent-ondemand",
            "namespace": e.get("CONDUIT_ONDEMAND_NAMESPACE") or "default",
            "parallel": e.get("CONDUIT_ONDEMAND_PARALLEL") or "1"}
    if e.get("CONDUIT_ONDEMAND_NOMAD_TOKEN"):
        opts["token_env"] = "CONDUIT_ONDEMAND_NOMAD_TOKEN"
    elif e.get("CONDUIT_ONDEMAND_NOMAD_TOKEN_FILE"):
        opts["token_file"] = e["CONDUIT_ONDEMAND_NOMAD_TOKEN_FILE"]
    return NomadProvider("", opts)


def round_once(p, maximum: int, log=print) -> int:
    """One check: dispatches what the queue needs. Returns the number of agents started."""
    wanted, _ = _sdk()
    q = queue_counts()
    alive = p.alive()
    state.update(alive=alive, checked=time.time())
    n = wanted(q, alive, maximum, int(p.options["parallel"]))
    if n:
        ids = p.launch(n)
        state["dispatched"] += len(ids)
        log(f"ondemand: {q['ready']} ready, {alive} agents → dispatched {', '.join(ids)}", flush=True)
        return len(ids)
    return 0


def start():
    if not os.environ.get("CONDUIT_ONDEMAND_NOMAD"):
        return
    try:
        p = provider()
    except ImportError as e:
        print(f"ondemand: SDK not found ({e}), agents are not dispatched", file=sys.stderr, flush=True)
        return
    maximum = int(os.environ.get("CONDUIT_ONDEMAND_MAX") or 4)
    interval = float(os.environ.get("CONDUIT_ONDEMAND_INTERVAL") or 10)
    print(f"ondemand: dispatching {p.job} on {p.options['addr']} while runs wait (up to {maximum})", flush=True)

    def loop():
        while True:
            try:
                round_once(p, maximum)
                if state["error"]:
                    print("ondemand: Nomad reachable again", flush=True)
                state["error"] = ""
            except Exception as e:   # Nomad briefly gone: next round; log a lasting error once, not every round
                if str(e) != state["error"]:
                    print(f"ondemand: {e}", file=sys.stderr, flush=True)
                state["error"] = str(e)
            time.sleep(interval)
    threading.Thread(target=loop, name="ondemand", daemon=True).start()
