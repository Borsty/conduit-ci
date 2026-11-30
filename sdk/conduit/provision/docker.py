"""Docker provider: agents as containers on this host (testing, or a single big build machine).

Options: ``image`` (default ``conduit-ci``, the Dockerfile in the repo root), ``token_env`` (name of the
environment variable holding the agent token here, default ``CONDUIT_TOKEN``), ``network``, ``work_dir`` (default
``/var/lib/conduit-work``, mounted at the same path so step containers' bind mounts resolve on the host, as in
docker-compose.yml), ``volume`` (one extra ``-v`` mount, e.g. local repos). The host's Docker socket is mounted: the agent is root on this host, as every agent is.
"""
from __future__ import annotations

import os
import subprocess

from . import Provider

LABEL = "conduit.provisioned=1"


class DockerProvider(Provider):
    def alive(self) -> int:
        out = subprocess.run(["docker", "ps", "-q", "--filter", f"label={LABEL}"], capture_output=True, text=True,
                             check=True).stdout
        return len(out.split())

    def launch(self, count: int) -> list[str]:
        o = self.options
        token_env = o.get("token_env", "CONDUIT_TOKEN")
        if not os.environ.get(token_env):
            raise RuntimeError(f"${token_env} is not set (agent token)")
        env = dict(os.environ, CONDUIT_TOKEN=os.environ[token_env])   # by name: the value never shows up in `ps`
        cmd = ["docker", "run", "-d", "--rm", "--label", LABEL, "-e", "CONDUIT_TOKEN",
               "-v", "/var/run/docker.sock:/var/run/docker.sock", "--entrypoint", "python"]
        work = o.get("work_dir", "/var/lib/conduit-work")
        cmd += ["-e", f"TMPDIR={work}", "-v", f"{work}:{work}"]
        if o.get("volume"):
            cmd += ["-v", o["volume"]]
        if o.get("network"):
            cmd += ["--network", o["network"]]
        cmd += [o.get("image", "conduit-ci"), *self.agent_command()[3:]]   # the image's entrypoint: "agent …"
        return [subprocess.run(cmd, capture_output=True, text=True, check=True, env=env).stdout.strip()[:12]
                for _ in range(count)]
