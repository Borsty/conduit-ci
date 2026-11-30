"""Ready-made building blocks for Java/Spring Boot pipelines: Maven/Gradle, JUnit reports, Nomad deploys,
Apidog tests, Snyk scans, Terraform with cloud auth (OIDC), the release decision matrix and deploy windows. One module per integration; new ones (e.g. ``ec2``)
go next to them and are re-exported here.

Every function takes the step's ``ctx`` and calls ``ctx.sh``, so it runs in the step's image (or the given
``image``). Status 2026-11-28: **not yet tested** against real Spring Boot/Nomad/Apidog environments, only the
mechanics (containers, network, JUnit parsing).
"""
from .apidog import apidog
from .build import gradle, junit, maven
from .cloud import PROVIDERS as CLOUD_PROVIDERS, cloud_auth
from .images import (AWS_CLI_IMAGE, GRADLE_IMAGE, MAVEN_IMAGE, NODE_IMAGE, NOMAD_IMAGE, PYTHON_IMAGE, SNYK_GRADLE_IMAGE, SNYK_IMAGE,
                     SNYK_MAVEN_IMAGE, SNYK_NODE_IMAGE, TERRAFORM_IMAGE)
from .nomad import nomad_deploy
from .placeholders import fill_placeholders, properties
from .registry import ecr_login
from .release import PATHS, gate, not_manual, route
from .snyk import snyk
from .terraform import terraform
from .window import weekend_gate

__all__ = ["apidog", "cloud_auth", "CLOUD_PROVIDERS", "terraform", "TERRAFORM_IMAGE", "gradle", "junit", "maven", "nomad_deploy", "snyk", "ecr_login", "fill_placeholders", "properties", "AWS_CLI_IMAGE", "route", "gate", "not_manual", "PATHS", "weekend_gate",
           "GRADLE_IMAGE", "MAVEN_IMAGE", "NODE_IMAGE", "NOMAD_IMAGE", "PYTHON_IMAGE", "SNYK_GRADLE_IMAGE", "SNYK_IMAGE",
           "SNYK_MAVEN_IMAGE", "SNYK_NODE_IMAGE"]
