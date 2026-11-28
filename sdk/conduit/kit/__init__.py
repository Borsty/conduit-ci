"""Ready-made building blocks for Java/Spring Boot pipelines: Maven/Gradle, JUnit reports, Nomad deploys,
Apidog tests, Snyk scans and the release decision matrix. One module per integration; new ones (e.g. ``ec2``)
go next to them and are re-exported here.

Every function takes the step's ``ctx`` and calls ``ctx.sh``, so it runs in the step's image (or the given
``image``). Status 2026-11-28: **not yet tested** against real Spring Boot/Nomad/Apidog environments, only the
mechanics (containers, network, JUnit parsing).
"""
from .apidog import apidog
from .build import gradle, junit, maven
from .images import (GRADLE_IMAGE, MAVEN_IMAGE, NODE_IMAGE, NOMAD_IMAGE, PYTHON_IMAGE, SNYK_GRADLE_IMAGE, SNYK_IMAGE,
                     SNYK_MAVEN_IMAGE, SNYK_NODE_IMAGE)
from .nomad import nomad_deploy
from .release import PATHS, gate, not_manual, route
from .snyk import snyk

__all__ = ["apidog", "gradle", "junit", "maven", "nomad_deploy", "snyk", "route", "gate", "not_manual", "PATHS",
           "GRADLE_IMAGE", "MAVEN_IMAGE", "NODE_IMAGE", "NOMAD_IMAGE", "PYTHON_IMAGE", "SNYK_GRADLE_IMAGE", "SNYK_IMAGE",
           "SNYK_MAVEN_IMAGE", "SNYK_NODE_IMAGE"]
