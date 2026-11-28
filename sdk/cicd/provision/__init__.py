"""Agent provisioning: start build agents on demand while runs are queued.

``python -m cicd provision --provider docker|ec2|module:Class`` polls ``GET /api/agent/queue`` and asks the
provider for more agents when runs wait and fewer than ``--max`` agents are alive. Agents are started with
``agent --idle SEC`` and end themselves when there is no work; the provisioner never stops anything, so a crash
of the provisioner cannot kill a running build.

A provider is any class with ``alive() -> int`` (agents of this provider that still exist, including booting ones)
and ``launch(count: int) -> list[str]`` (returns ids). Constructor: ``Provider(server, options: dict)``.
"""
from __future__ import annotations

import importlib
import math
import time

PROVIDERS = {"docker": "cicd.provision.docker:DockerProvider", "ec2": "cicd.provision.ec2:Ec2Provider"}


class Provider:
    """Base class; subclasses set the agent command via :meth:`agent_command`."""

    def __init__(self, server: str, options: dict):
        self.server, self.options = server, options

    def alive(self) -> int:
        raise NotImplementedError

    def launch(self, count: int) -> list[str]:
        raise NotImplementedError

    def agent_command(self) -> list[str]:
        o = self.options
        return ["python", "-m", "cicd", "agent", "--server", self.server, "--idle", str(o.get("idle", 300)),
                "--parallel", str(o.get("parallel", 1))]


def load_provider(spec: str, server: str, options: dict) -> Provider:
    module, _, cls = PROVIDERS.get(spec, spec).partition(":")
    if not cls:
        raise ValueError(f"unbekannter Provider {spec!r} (docker, ec2 oder modul:Klasse)")
    return getattr(importlib.import_module(module), cls)(server, options)


def wanted(queue: dict, alive: int, maximum: int, per_agent: int) -> int:
    """How many agents to start now: enough for the waiting runs, never above ``maximum``.
    Agents that are alive but idle (booting, or between runs) count as capacity for queued runs."""
    busy = queue.get("starting", 0) + queue.get("running", 0)
    free = max(0, alive * per_agent - busy)
    need = math.ceil(max(0, queue.get("queued", 0) - free) / per_agent)
    return max(0, min(need, maximum - alive))


def loop(client, provider: Provider, maximum: int, interval: float, once: bool = False, log=print):
    per_agent = int(provider.options.get("parallel", 1))
    while True:
        try:
            q = client.get("/api/agent/queue")
            alive = provider.alive()
            n = wanted(q, alive, maximum, per_agent)
            if n:
                ids = provider.launch(n)
                log(f"[cicd] {q['queued']} wartend, {alive} Agents → {len(ids)} gestartet: {', '.join(ids)}", flush=True)
        except Exception as e:   # Server oder Cloud kurz weg: nächste Runde
            log(f"[cicd] provision: {e}", flush=True)
        if once:
            return
        time.sleep(interval)
