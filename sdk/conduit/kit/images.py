"""Default images of the kit. Snyk needs the project's build tool in the image for dependency scans."""
from __future__ import annotations


MAVEN_IMAGE = "maven:3.9-eclipse-temurin-21"
GRADLE_IMAGE = "gradle:8-jdk21"
NOMAD_IMAGE = "hashicorp/nomad:1.9"
NODE_IMAGE = "node:22-alpine"
PYTHON_IMAGE = "python:3.13-alpine"
# For dependency scans Snyk needs the project's build tool in the image (dependency tree):
SNYK_IMAGE = "snyk/snyk:alpine"              # code, container, iac
SNYK_MAVEN_IMAGE = "snyk/snyk:maven-3-jdk-21"
SNYK_GRADLE_IMAGE = "snyk/snyk:gradle-8-jdk21"
SNYK_NODE_IMAGE = "snyk/snyk:node"
TERRAFORM_IMAGE = "hashicorp/terraform:1.10"
AWS_CLI_IMAGE = "amazon/aws-cli:2.42.7"
