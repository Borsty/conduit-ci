<img src="server/static/favicon.svg" width="64" alt="" align="right">

# Conduit CI

**A small, self-hosted CI/CD server where pipelines are plain Python.**
Steps run in Docker containers, the same pipeline runs on your laptop and on a build agent, and a fast web UI
shows runs, logs, deployments and whatever widgets your pipeline wants to show.

```python
from conduit import Pipeline

p = Pipeline("app", image="python:3.13-slim")

@p.step()
def test(ctx):
    ctx.sh("pip install -e . && pytest -q")
    ctx.ui.badge("Tests", "green", tone="ok")

@p.step(image="node:22-alpine")
def frontend(ctx):
    ctx.sh("npm ci && npm run build")

@p.step(needs=[test, frontend], when=lambda ctx: not ctx.local)
def deploy(ctx):
    ctx.sh("./deploy.sh", env={"TOKEN": ctx.secret("DEPLOY_TOKEN")})
```

```sh
python -m conduit run            # runs locally, in Docker, exactly like the agent would
```

## Features

- **Pipelines in Python**: steps, dependencies (`needs`), ordering (`after`), conditions (`when`, also declarative on parameters: `when="publish"`, `when={"env": "prod"}`), parallel execution,
  parameters, shared variables. No YAML DSL to learn.
- **Docker per image**: steps with the same image share one container, steps with their own image get their own.
  Service containers (databases, the app under test) in a per-run network, named build caches, `docker build` (BuildKit). Optionally the agent starts step containers as Nomad jobs, sized per image, and stops each one once no later step needs it.
- **Local first**: `python -m conduit run` works offline; `--report` streams the run into the UI.
- **Server**: Python standard library + SQLite, one dependency for crypto. Web UI, workspaces (defined in the config, switched in the nav), folders and tags,
  build monitor for wall screens, a Home page (24 h / 7 d numbers, runs per day, failing pipelines) with per-user favourites (star pipelines and folders), a switchable Jenkins-like layout (job table with status ball and weather, multibranch branches, stage view), deployments page with live Nomad status.
- **Secrets**: typed (private key, token, username/password, config file such as Maven `settings.xml`, text), AES-256-GCM encrypted at rest, master key kept apart from the database, masked in every log,
  write-only in the UI.
- **Release flows**: trigger other pipelines (`ctx.trigger`), human approvals (`ctx.approve`, approvers and auto-approval per workspace), a decision matrix
  that routes a change to manual / button / dark / continuous deployment.
- **Login**: local users (scrypt) and optional **OIDC single sign-on** (Keycloak or any OIDC provider).
- **Built-in MCP server** so AI assistants can list runs, read logs and trigger pipelines.
- **Kit** for Java shops: Maven, Gradle, JUnit reports, Snyk, Apidog, Nomad deploys (to a cluster configured per workspace, with non-secret cluster properties), a weekend deploy gate (`kit.weekend_gate`).
- **Terraform and cloud access via OIDC**: `kit.terraform` (plan → summary → approval → apply of the saved plan); Conduit is an OIDC identity provider for steps, so AWS roles are assumed with short-lived tokens (`AssumeRoleWithWebIdentity`) instead of stored keys, and a `prod` role can require a human approval.
- **Artifacts**: upload files per run (`ctx.upload`), content-addressed store on the data volume or S3, download
  in the run view. HTML artifacts open in a new tab, sandboxed.
- **Test reports**: JUnit, Surefire and Apidog results via `ctx.test_report`, failing cases, a trend per pipeline and
  flaky-test detection. Log search over recent runs.
  Live progress panels for docker build, Maven, Nomad deploys (with the changed fields of the plan), Apidog CLI test runs and Terraform plan/apply, each step with its own collapsible log, ETA from recent step times. Step headers show the `when` condition, the image and, while running, elapsed vs. usual duration.
- **Build parameters** per job: text, multi-line, dropdown, number and checkbox fields with scripted defaults (`R-{next}`, `{inc:revision}`, `{date}`, `{branch}`, `{branch~main|release/.*}`), validated on the server.
- **Multibranch jobs**: a branch regex per job; new branches are discovered by the poller and webhooks, each built on its own, branch chosen when triggering.
- **Re-run from the failed step**: same commit and parameters, passed steps skipped, their uploads and `ctx.vars`
  restored.
- **Scaling**: agent labels, re-queue of runs whose agent was lost, concurrency limits (global and per job).
- **Integrations**: `conduit trigger` / REST trigger with scoped tokens, GitHub webhooks with commit status, notifications, Prometheus `/metrics` (Bearer token).

## Quick start (Docker Compose)

```sh
git clone <this repo> conduit && cd conduit
docker compose up -d --build
docker compose exec -T server python server.py adduser admin    # type the password (min. 12 chars), Enter
```

Open <http://localhost:8000/>, create a job with repository `/repos/examples` and file `pipeline.py`, press *Run*.
The bundled agent picks it up and runs the steps on the host's Docker.

The master key and the agent token are generated on first start in the `keys` volume. **Back up that volume**:
without the key, stored secrets cannot be decrypted.

## Documentation

| | |
|---|---|
| [Pipelines](docs/pipelines.md) | Writing pipelines: steps, containers, services, secrets, UI widgets, release flows, the kit |
| [API tests with Apidog](docs/apidog.md) | `kit.apidog`: token, choosing scenario/suite/project/branch, target host, variables and secrets, run options |
| [Cloud access & Terraform](docs/cloud-auth.md) | OIDC tokens for steps, AWS role setup, `kit.terraform`, key rotation |
| [Extending](docs/extending.md) | Own helpers, new kit modules, new `ctx` methods, widgets and event kinds |
| [Configuration](docs/configuration.md) | YAML config file, environment overrides, every option, OIDC/Keycloak |
| [Deployment](docs/deployment.md) | Docker, Docker Compose, Nomad, reverse proxy, agents, backups |
| [Integrations](docs/integrations.md) | CLI, REST/agent protocol, MCP server, web UI (Home, favourites, Jenkins layout), build monitor |

## Architecture

```mermaid
flowchart LR
    browser[Browser] --> server
    laptop["Laptop<br/>(conduit run --report)"] --> server
    server["<b>Server</b><br/>UI · API · SQLite"]
    agent["<b>Agent</b><br/>(SDK)"]
    agent -- "claim job (poll / SSE)" --> server
    server -- "job, secrets" --> agent
    agent -- "events, logs, status" --> server
    agent -- "docker run" --> containers["Step and service containers"]
    agent -- "HTTP" --> nomad["Nomad (live status)"]
```

The server never builds anything and needs no Docker socket. Agents (the SDK in `agent` mode) pull queued runs,
check out the repository, execute the pipeline and stream events back.

| Directory | Contents |
|---|---|
| `server/` | `server.py` (CLI), package `conduit_server/` (store, vault, accounts, runs, views, web router, `api/` routes per area, MCP, OIDC), web UI (`static/`) |
| `sdk/conduit/` | Python SDK and CLI (standard library only): DSL, runner, agent, kit |
| `deploy/` | Example config (`conduit.example.yaml`), Nomad ACL policies (`nomad/acl/`), Nomad jobs (`nomad/conduit.nomad.hcl` server + agent, `nomad/conduit-server.nomad.hcl` server with an optional agent sidecar, `nomad/conduit-agent.nomad.hcl` agent only) and Conduit's own self-deploy pipeline (`conduit.pipeline.py`) |
| `examples/` | Example pipelines: basics, Spring Boot, Nomad demo, a two-service shop with a release pipeline |
| `Dockerfile` | One image `conduit-ci` for server and agent; the command picks the role (`serve`, `agent …`), see [Deployment](docs/deployment.md) |

## Security notes

- An agent with the Docker socket is **root on its host**. Run only pipelines you trust, ideally on a dedicated machine.
- Users have a global role (admin, dev, viewer). API tokens are scoped to the secrets they may read and the pipelines they may start; secret reads are audited.
- Put the server behind HTTPS; cookies are `Secure` unless `insecure_cookie` is set.
- Give Conduit a scoped Nomad token, never a management token ([policies](docs/deployment.md#nomad-with-acls)).

## Status

Personal project, used on a home server.

## License

[Apache License 2.0](LICENSE). Copyright 2026 Sebastian Jandt.
