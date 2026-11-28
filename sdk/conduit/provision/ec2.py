"""EC2 provider: one (Spot) instance per agent, via the AWS CLI (the SDK stays standard-library only).

The instance installs nothing itself: use an AMI with Docker, git, Python 3 and the SDK (``sdk_dir``) baked in.
Its user data reads the agent token from SSM Parameter Store with the instance role (the token is never in the
user data), runs ``agent --idle SEC`` and then powers off; ``InstanceInitiatedShutdownBehavior=terminate`` turns
that into termination, so idle agents cost nothing.

Options (``--opt key=value``): ``ami`` (required), ``instance_type`` (default ``t3.large``), ``subnet``,
``security_group``, ``key_name``, ``instance_profile`` (role with ``ssm:GetParameter`` on ``token_param``),
``token_param`` (default ``/conduit/agent-token``, SecureString), ``region``, ``spot`` (default ``1``),
``sdk_dir`` (default ``/opt/conduit/sdk``), ``tag`` (default ``conduit-agent``), plus ``idle``/``parallel`` of every provider.
Status 2026-11-28: **not tested against AWS**; only the generated CLI calls are checked offline.
"""
from __future__ import annotations

import json
import shlex
import subprocess

from . import Provider


class Ec2Provider(Provider):
    def __init__(self, server, options):
        super().__init__(server, options)
        if not options.get("ami"):
            raise ValueError("ec2: option ami=… missing")

    def _aws(self, *args) -> dict:
        cmd = ["aws", "ec2", *args, "--output", "json"]
        if self.options.get("region"):
            cmd += ["--region", self.options["region"]]
        out = subprocess.run(cmd, capture_output=True, text=True)
        if out.returncode:
            raise RuntimeError(f"aws ec2 {args[0]}: {out.stderr.strip()[:300]}")
        return json.loads(out.stdout or "{}")

    @property
    def tag(self) -> str:
        return self.options.get("tag", "conduit-agent")

    def alive(self) -> int:
        res = self._aws("describe-instances", "--filters", f"Name=tag:conduit,Values={self.tag}",
                        "Name=instance-state-name,Values=pending,running")
        return sum(len(r["Instances"]) for r in res.get("Reservations", []))

    def user_data(self) -> str:
        o = self.options
        param, sdk = o.get("token_param", "/conduit/agent-token"), o.get("sdk_dir", "/opt/conduit/sdk")
        region = f" --region {shlex.quote(o['region'])}" if o.get("region") else ""
        agent = " ".join(shlex.quote(a) for a in ["python3", *self.agent_command()[1:]])
        return "\n".join([
            "#!/bin/bash",
            "trap 'shutdown -h now' EXIT",   # always end the instance, also when the agent fails
            f"export CONDUIT_TOKEN=$(aws ssm get-parameter --with-decryption --name {shlex.quote(param)}{region} "
            "--query Parameter.Value --output text)",
            f"cd /tmp && PYTHONPATH={shlex.quote(sdk)} {agent}",
            ""])

    def run_instances_args(self, count: int) -> list[str]:
        o = self.options
        args = ["run-instances", "--image-id", o["ami"], "--instance-type", o.get("instance_type", "t3.large"),
                "--count", str(count), "--user-data", self.user_data(),
                "--instance-initiated-shutdown-behavior", "terminate",
                "--tag-specifications", f"ResourceType=instance,Tags=[{{Key=conduit,Value={self.tag}}},"
                                        f"{{Key=Name,Value={self.tag}}}]"]
        if str(o.get("spot", "1")).lower() in ("1", "true", "yes"):
            args += ["--instance-market-options",
                     json.dumps({"MarketType": "spot", "SpotOptions": {"SpotInstanceType": "one-time",
                                                                       "InstanceInterruptionBehavior": "terminate"}})]
        for key, flag in (("subnet", "--subnet-id"), ("key_name", "--key-name"), ("security_group", "--security-group-ids")):
            if o.get(key):
                args += [flag, o[key]]
        if o.get("instance_profile"):
            args += ["--iam-instance-profile", f"Name={o['instance_profile']}"]
        return args

    def launch(self, count: int) -> list[str]:
        res = self._aws(*self.run_instances_args(count))
        return [i["InstanceId"] for i in res.get("Instances", [])]
