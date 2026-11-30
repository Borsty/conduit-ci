# Writing pipelines

A pipeline is a Python file (by default `pipeline.py`) that creates a `Pipeline` and decorates step functions.
The SDK is standard-library-only: `PYTHONPATH=path/to/conduit/sdk` is all you need (no install step).

```python
from conduit import Pipeline, kit

p = Pipeline("shop-api", image="maven:3.9-eclipse-temurin-21", caches={"m2": "/root/.m2"}, parallel=4)

@p.step()
def build(ctx):
    kit.maven(ctx, "verify")                       # runs mvn, JUnit results in the Results lane + widgets

@p.step(needs=[build], image="host")
def image(ctx):
    ctx.vars["img"] = ctx.docker_build(f"shop-api:{ctx.params.get('version', 'dev')}")

@p.step(needs=[image], after=[build], allow_failure=True, when=lambda ctx: not ctx.local)
def deploy_test(ctx):
    kit.nomad_deploy(ctx, "deploy/test.nomad.hcl", vars={"image": ctx.vars["img"]}, cluster="test")
```

## Running

```sh
python -m conduit steps                          # show steps, images, dependencies
python -m conduit run                            # everything, in Docker
python -m conduit run -s test -s lint            # only these steps
python -m conduit run -p version=1.2.3           # parameters → ctx.params
python -m conduit run --no-docker --offline      # no Docker, no server (also no server secrets)
python -m conduit login https://ci.example.com <token>   # once; token from "Agents & Tokens"
python -m conduit run --report                   # the run appears in the UI, secrets come from the server
python -m conduit agent                          # pick up runs started in the UI
python -m conduit trigger <pipeline> -p k=v --wait   # start a pipeline on the server (token with trigger scope)
```

### Private repositories

A job's **Git credentials** field names a secret (scope of the job's workspace) that the agent uses for the clone; its
dropdown lists only secrets of the types below:

- **Private key** (SSH, value starts with `-----BEGIN`): use a `git@host:owner/repo.git` URL. The host key is accepted
  on first contact (no pinning). The poller cannot use SSH keys, so "watch branch" does not work: use a webhook.
- **Token**: use an `https://` URL; sent as `x-access-token:<token>` Basic auth, which GitHub,
  Gitea and GitLab accept. Also used by the poller.
- **Username / password**: `https://` URL, sent as Basic auth (e.g. Bitbucket app passwords). Also used by the poller.

The agent's token needs read access to that secret. Leave the field empty for public repositories.

## Build parameters

A job can define typed parameters (job drawer → *Build parameters*): text, multi-line text, dropdown, number
(optional min/max), checkbox (`"true"`/`"false"`), each with label, help, *required* and a default. **Build** then opens a form with the
parameters filled in; without definitions it starts right away. Values arrive as `ctx.params` (strings).

Parameters can also be declared in the pipeline file, next to the code that uses them:

```python
p = Pipeline("app")
p.param("version", default="{inc:version|1.0.0}", required=True, help="tag of the release")
p.param("target", type="choice", choices=["test", "prod"], default="test")
p.param("publish", type="bool", default=False)
```

`p.param(name, type="text", default="", label="", help="", choices=None, required=False, min=None, max=None)`
takes the same fields as the job drawer. The agent reports them every time it loads the file, so the Build form
follows the pipeline after the next run. To pick up a new parameter without building, use **↻ Scan pipeline
file** (job drawer or Build form, `POST /api/jobs/<id>/scan`): a run with source `scan` that only loads the file and
reports its steps and parameters. A parameter defined in the job drawer with the same name wins over the file.

Defaults are small templates, filled by the server when the run is created (UI, API, webhook, poller, MCP alike):

| Placeholder | Value |
|---|---|
| `{next}` / `{last}` | number of the new / previous build |
| `{date}` / `{datetime}` | `2026-11-29` / `20261129-1731` (UTC) |
| `{year}` / `{yy}` / `{week}` | `2026` / `26` / ISO week with two digits, `01` … `53` (UTC); e.g. `1.{yy}{week}.{next}` → `1.2649.17` |
| `{branch}` (or `{ref}`) | branch the run builds |
| `{branch~REGEX}` | `true` if the whole branch name matches REGEX, else `false` (REGEX without braces), e.g. checkbox "publish" with default `{branch~main\|release/.*}` |
| `{prev:NAME}` | value of parameter NAME in the latest build that had it |
| `{inc:NAME}` / `{inc:NAME\|R-1}` | that value with its last number + 1 (`R-041` → `R-042`), with a fallback for the first build |

`{{` and `}}` are literal braces. Example "revision": `R-{next}` or `{inc:revision|1.0.0}`. A value given when
triggering wins over the default; invalid values (not a choice, not a number, out of range, missing required)
are refused with HTTP 400 and no run is created. Parameters without a definition pass through unchanged.
`GET /api/jobs/<id>/params[?ref=BRANCH]` returns the definitions with the values the defaults would get now.

### Multibranch

A job's *Multibranch* field takes a regex (e.g. `main|release/.*|feature/.*`); the whole branch name must match.
**Build** offers a searchable list of the matching branches, read live from the remote for HTTPS repos (with the job's
token, if any); for SSH repos it lists the branches the poller or webhooks have seen.
Then "watch branch" and the GitHub webhook build every matching branch, each on its own (a queued run per branch
absorbs further pushes to it). The poller's first look only remembers the branches; branches that appear later are
built right away, deleted ones are forgotten. **Build** asks for the branch (the job's branch is the default) and
re-fills the parameter defaults for it; `POST /api/jobs/<id>/trigger` takes `{"ref": "feature/x"}`. A branch outside
the filter is refused with 400. The pipeline card shows the latest run per branch.

## Steps

`@p.step(name=None, *, needs=(), after=(), image=None, allow_failure=False, when=None, title="", description=None, memory=None)`

| Argument | Meaning |
|---|---|
| `needs` | Dependencies. If one fails, this step is **skipped**. |
| `after` | Ordering only: runs after these, even if they failed (cleanup, reports). |
| `image` | Container image for this step; default is the pipeline's `image`. `"host"` runs on the agent itself. |
| `allow_failure` | A failure is shown as such but does not fail the run. |
| `memory` | MB, hard limit of the step's container (e.g. `memory=8192` for a Snyk scan of a large Maven project). Default with Nomad step containers: the image's size from the agent's `CONDUIT_STEPS_SIZES` (AWS CLI and Nomad 512, `kit.NODE_IMAGE` 2048, Maven 4096), else `CONDUIT_STEPS_MEMORY` (4096); unlimited with plain Docker. With Nomad it is also the reservation: the container is placed on any node with that much free, so `memory=2048` asks for less than the default. Steps with the same image share a container only if their `memory` matches too. |
| `title` | Shown instead of the name in the run view (the name stays the id for `needs`, tabs and logs). |
| `description` | One line under the title; default: the first line of the docstring. |
| `when` | Condition; skips the step when not met (steps that `need` it are skipped too). `callable(ctx) -> bool`, or on build parameters: `"publish"` (true: anything but empty/false/0/no/off), `"!publish"` (the opposite), or `{"env": "prod", "region": ["eu", "us"], "tag": re.compile(r"v\d+")}` (all must match: equal, one of a list, whole-value regex). Parameter conditions are shown in the step's header in the run view. |

### Conditional steps

```python
@p.step(needs=[build], when="publish")            # checkbox parameter "publish" (e.g. default {branch~main})
def push_image(ctx): ...

@p.step(needs=[push_image], when={"env": ["stage", "prod"]})
def deploy(ctx): ...                               # skipped (with push_image) when publish is false
```

A skipped step shows the reason in its header and log ("condition not met (publish)", "dependency skipped").

Steps without a relation run in parallel, at most `Pipeline(parallel=N)` at once (`1` = sequential).
Cycles and unknown dependencies are reported before anything runs.

## Containers

- One container per image (and `memory`) and run: steps with the same image share it (state such as installed
  packages carries over), steps with a different image get their own.
- A container is stopped as soon as no pending or running step needs its image any more, so a run holds only what
  its current steps use (on Nomad it frees the node). A later `ctx.sh(image=…)` starts it again from scratch.
- The pipeline's directory is mounted at `/workspace` (also `$CONDUIT_WORKSPACE`).
- `Pipeline(env={...})` sets environment variables in every step; `ctx.sh(cmd, env={...})` per command.
- `Pipeline(caches={"m2": "/root/.m2"})` mounts the named volume `conduit-cache-m2` into every step container.
  Caches survive runs on purpose.
- `--no-docker` runs every step directly on the machine.

## The context `ctx`

| | |
|---|---|
| `ctx.sh(cmd, env=None, check=True, image=None)` | Run a shell command in the step's container. Returns the exit code; raises on failure if `check`. |
| `ctx.log(text)` | Write a line to the step log. |
| `ctx.secret_file(name)` | Writes a secret (e.g. type *Config file*: a Maven `settings.xml`, `.npmrc`, kubeconfig) to `.conduit-secrets/<name>` in the workspace and returns that relative path, valid in `ctx.sh` on the host and in containers: `ctx.sh(f"mvn -s {ctx.secret_file('MAVEN_SETTINGS')} deploy")`. Deleted when the run ends; its content is not masked line by line, so don't print it, and keep `.conduit-secrets/` out of anything you commit or archive. |
| `ctx.write_secret_file(name, value)` | Like `secret_file` for a value the step made itself (e.g. a token): writes it to `.conduit-secrets/<name>` and returns the relative path. Same rules: deleted when the run ends, not masked line by line. |
| `ctx.id_token(audience, environment=None, ttl=None)` | Short-lived OIDC token signed by the server for cloud federation (AWS, …); only in runs an agent claimed. Usually via `kit.cloud_auth`, see [Cloud access](cloud-auth.md). |
| `ctx.path(rel, image=None)` | Absolute path of a workspace file as a command in `image` sees it (`/workspace/…` in containers). |
| `ctx.login(name)` | A *Username / password* secret as `(user, password)`; the password is masked in the log. |
| `ctx.secret(name)` | Secret value: `CONDUIT_SECRET_<NAME>` from the environment first, then the server. Masked as `•••` in all logs. |
| `ctx.vars` | Dict shared between steps of the run. Parallel steps must not write the same key. JSON values are kept with each passed step (secrets masked, up to 64 KB) for a re-run from the failed step. |
| `ctx.params` | Run parameters (`-p k=v`, UI, `ctx.trigger`). |
| `ctx.server` | URL of the server the run reports to (`None` locally). |
| `ctx.local` | `True` when the run does not report to a server. |
| `ctx.workspace` | Path of the checkout on the agent. |
| `ctx.number` / `ctx.branch` / `ctx.sha` | Build number on the server (`None` for local runs), branch the run builds, commit of the checkout. |
| `ctx.service(...)` | Start a helper container, see below. |
| `ctx.docker_build(tag, context=".", dockerfile=None, build_args=None, tags=(), env=None)` | `docker build` on the agent; records an artifact. `tags`: more tags of the same image; `env`: for the docker CLI (e.g. from `kit.ecr_login`). Returns the tag. |
| `ctx.docker_push(*tags, env=None)` | `docker push` of each tag on the agent. |
| `ctx.artifact(name, type="image", digest=None)` | Record a build artifact for the Deployments page. |
| `ctx.upload(*globs, required=True)` | Keep workspace files with the run (e.g. `"dist/*.tar.gz"`), stored under their relative path and downloadable in the run view. No match fails the step unless `required=False`. Returns the names. |
| `ctx.download(name, run=None, dest=None)` | Fetch an artifact of this run (or of run `run`) into the workspace; returns the path. |
| `ctx.test_report(*globs, label="", fail=True, upload=False)` | Read JUnit XML reports (Surefire/Failsafe `"**/surefire-reports/TEST-*.xml"`, pytest `--junitxml`, Apidog `apidog run … -r junit`, anything JUnit-shaped) and attach them to the run: counts, a per-pipeline trend and the failing cases in the run view (up to 2000 cases per report, failures first). Fails the step if a test failed or errored, unless `fail=False`; `upload=True` also keeps the XML files as artifacts. Run the test command with `check=False` so the report is read even when it exits non-zero. |
| `ctx.cluster(name)` | The configured Nomad cluster `name` of the run's workspace: `addr_secret`, `token_secret`, `props` (its properties, a dict); used by `kit.nomad_deploy`. |
| `ctx.deployed(job, cluster="default", image=None, namespace="default")` | Record a deployment (done by `kit.nomad_deploy`). |
| `ctx.trigger(*jobs, params=None, wait=True, timeout=3600)` | Start other pipelines on the server, wait for all, return `{job: status}`. |
| `ctx.approve(message, timeout=86400, auto=False)` | Wait for a human to approve in the UI; returns the approver, raises on rejection. `auto` (bool, reason or `callable(ctx)`): approve automatically when truthy, if the workspace allows it (see [Approvals](#approvals)). Local runs need `CONDUIT_APPROVE=1` or a truthy `auto`. |

## UI widgets

Steps can put widgets in the side panel of the run view:

```python
ctx.ui.badge("Tests", "212/212", tone="ok")          # tone: info | ok | warn | err
ctx.ui.metric("Coverage", 87.5, unit="%", tone="ok")
ctx.ui.progress("Rollout", 0.6)
ctx.ui.link("Report", "https://…")
ctx.ui.table("Slowest tests", [{"test": "x", "ms": 812}])
ctx.ui.findings("Scan", {"critical": 1, "high": 4, "medium": 0, "low": 2}, rows)   # C/H/M/L badges; click opens rows
ctx.ui.markdown("**Changelog** …")
ctx.ui.theme(accent="#c9854a", title="Shop API")
```

## Service containers

```python
@p.step(needs=[image], image="host")
def services(ctx):
    ctx.service("db", "postgres:17-alpine", env={"POSTGRES_PASSWORD": "test"}, wait_log="ready to accept")
    ctx.service("app", ctx.vars["img"], port=8080, wait_http="/actuator/health")   # → http://app:8080
```

- Each run has its own Docker network `conduit-<id>`; steps and services join it and reach services by name.
- `wait_http` polls from a throw-away `busybox` container inside the network; `wait_log` waits for text in the log.
- At the end of the run the last 60 log lines of each service are attached (`svc:<name>`), then containers and
  network are removed.
- `ctx.service_logs(name, tail=200)` returns the last `tail` log lines of a service as text (empty if the service is unknown).
- Without Docker (`--no-docker`) `port` is published on `127.0.0.1`.

## Release flows

A release pipeline starts the service pipelines and decides how a change reaches production:

```python
from conduit import Pipeline, kit

p = Pipeline("shop-release", image="host")

@p.step()
def test(ctx):
    ctx.trigger("shop-catalog", "shop-cart", params={"target": "test"})

@p.step(needs=[test])
def matrix(ctx):
    kit.route(ctx)                 # reads ticket fields from ctx.params → ctx.vars["route"]

@p.step(needs=[matrix], when=kit.not_manual)
def prod(ctx):
    kit.gate(ctx, "Prod deploy")   # button: waits for approval; dark/cd: continues
    ctx.trigger("shop-catalog", params={"target": "prod"})
```

`kit.route` maps fields such as `issue_type`, `severity`, `points`, `flag`, `risk` and `tests` to one of
*manual*, *button*, *dark* or *cd*, depending on the maturity `stage` (1–4). A change without fields stays manual.
See `examples/shop/` for a complete two-service setup.

## Approvals

Workspaces stay separated: a pipeline only uses the secrets and Nomad clusters of its own workspace, and there is no
way to carry a run from one workspace into another. A production pipeline lives in the production workspace and
gates its deployment with `ctx.approve`:

```python
p = Pipeline("app-prod", image="host")

@p.step()
def deploy(ctx):
    ctx.approve("Deploy to prod?", auto=lambda c: c.params.get("hotfix") == "true" and "hotfix")
    kit.nomad_deploy(ctx, "app.nomad.hcl", vars={"image": ctx.params["image"]}, cluster="prod")
```

Who may approve, and whether `auto` is honoured, is set per workspace (`approvers`, `auto_approve` in the
[configuration](configuration.md#workspaces-optional)). Auto-approvals show in the run as "auto-approved (reason)".

## Deployments and Nomad

`kit.nomad_deploy(ctx, jobfile, vars=None, cluster="default", image=None, plan_only=False, job=None, namespace=None, image_ref=None, fill=None, fill_secret=None)`
runs `nomad job plan` and `nomad job run` in a container on a **configured cluster** and records the deployment.
Clusters are set up on the **Deployments** page (*+ Cluster*: name, secret holding the address, secret holding the
token) in the workspace of the pipeline; the pipeline only names the cluster, never secrets. A cluster that is not
configured in the run's workspace fails the step; the token needs the rights to submit jobs. The deployed image is
`image_ref`, else `vars["image"]` (use `image_ref` when the job file has no `image` variable).

A cluster can carry **properties** (key=value, not secret, e.g. `datacenter`, `domain`, `count`) so the same job
file fits test and prod. Use them in the pipeline (`ctx.cluster("prod")["props"]["domain"]`, e.g. as `vars=`), or let
the job file be preprocessed: with `fill=` (a placeholder regex) `kit.nomad_deploy` first fills the file from the
cluster's properties, plus a properties secret `fill_secret=` for values that are secret (it wins on equal keys):

```python
kit.nomad_deploy(ctx, "deploy/app.nomad.hcl", cluster="prod", fill=kit.placeholders.PLAIN)   # {{domain}}, {{count}}
kit.nomad_deploy(ctx, "deploy/app.nomad.hcl", cluster="prod", fill=kit.placeholders.JENKINS,  # {{PROPERTY_DOMAIN}}
                 fill_secret="APP_PROD_PROPS")
```

`fill` is off by default because Nomad's own `template` blocks use `{{ }}` too. `PLAIN` only fills a bare `{{name}}`
(`{{ env "X" }}` or `{{ .Name }}` stay), but a bare `{{name}}` in a template without such a property fails the step;
then use `JENKINS` or your own regex. Every placeholder needs a value. The filled file goes to `.conduit-secrets/`.

The nomad CLI runs in `hashicorp/nomad:<version>` matching the cluster: the step asks the cluster's Nomad for its
version (`/v1/agent/self`, from the agent host). That needs `agent { policy = "read" }` in the token's policy; without
it (or if Nomad is unreachable) the step logs why and uses `kit.NOMAD_IMAGE`. `image=` overrides both. `plan_only=True` stops after `nomad job plan`.

The **Deployments** page shows
built images, deployments, and per cluster the live job status, rollout and allocations. The live data comes from an
agent started with `--nomad` (the server itself does not talk to Nomad); the cluster's address and token are read
from the secrets named on the cluster. Which Nomad ACL policy the token needs: [Deployment](deployment.md#nomad-with-acls).

## The kit

| Function | |
|---|---|
| `kit.maven(ctx, goals="verify", args="")`, `kit.gradle(ctx, tasks="build")` | Build with caches; JUnit results in the Results lane (every case) and as widgets |
| `kit.junit(ctx, pattern, label)` | JUnit XML into the Results lane (via `ctx.test_report`, never fails the step) plus a count widget (and a pass-rate bar when tests failed); clicking the widget opens the list of all cases |
| `kit.snyk(ctx, mode, threshold="high", report_only=False, debug=False)` | Snyk `test` / `code` / `container` / `iac`, secret `SNYK_TOKEN`; fails at `threshold`. `report_only=True`: findings never fail the step; a scan that could not run (token, network, no project) marks it yellow (`allowed_failure`), the run goes on. `debug=True`: `snyk -d`, shows the output of the build tool Snyk runs (e.g. for `Child process failed`) |
| `kit.ecr_login(ctx, registry, auth=None)` | `docker login` to ECR; `auth` from `kit.cloud_auth` (`"aws-keys"` or `"aws"` with `image=kit.AWS_CLI_IMAGE`). Returns `{"DOCKER_CONFIG": …}` for `docker_build`/`docker_push` |
| `kit.fill_placeholders(ctx, src, secret=None, pattern=kit.placeholders.JENKINS, cluster=None)` | Fills `{{PROPERTY_X}}` (or `kit.placeholders.PLAIN`: `{{key}}`) in `src` from the properties of a configured `cluster` and/or a properties secret (secret wins; missing keys fail the step) into `.conduit-secrets/…`; returns that path, e.g. for `kit.nomad_deploy` |
| `kit.apidog(ctx, suite=…/scenario=…/folder=…/case=…/collection=…, environment=…, base_url=…, env_vars=…)` | Apidog CLI run: token secret `APIDOG_ACCESS_TOKEN`, project/branch, target host and variables (also from secrets), JUnit report and live panel; see [API tests with Apidog](apidog.md) |
| `kit.nomad_deploy(...)` | See above |
| `kit.terraform(ctx, dir, auth=…, apply_auth=…)` | init → plan → summary → approval → apply of the saved plan, outputs; see [Cloud access & Terraform](cloud-auth.md) |
| `kit.cloud_auth(ctx, "aws", role_arn=…)` | Environment for AWS via OIDC (no stored keys); `"aws-keys"` instead uses the static keys of a secret (`secret="AWS_KEYS"`, `ACCESS_KEY_ID:SECRET_ACCESS_KEY`). The provider functions are not exported by `kit`; `cloud_auth` is the entry point |
| `kit.route`, `kit.gate`, `kit.not_manual` | Release decision matrix |
| `kit.weekend_gate(ctx, override="weekend_override", days=kit.window.WEEKEND, tz="Europe/Berlin")` | First call in a prod step: fails it Friday to Sunday (in `tz`) unless the build parameter `override` is true (declare it with `p.param("weekend_override", type="bool", default="false")`); an override shows a warning badge. Jenkins: `preventWeekendDeployment` |

Own helpers and new kit modules: see [Extending](extending.md).

Snyk, Apidog and the Spring Boot examples have been exercised against fakes and a demo Nomad, not against every real
service configuration; check the output of your first runs.

## Examples

| Path | Shows |
|---|---|
| `examples/pipeline.py` | All basics: images, dependencies, widgets, secrets |
| `examples/springboot-demo/` | Spring Boot app: Maven → image → Snyk → test deploy → Apidog → prod |
| `examples/nomad-demo/` | nginx on Nomad with a rolling update |
| `examples/shop/` | Two services plus a release pipeline with approvals and the decision matrix |

## Re-run from the failed step

A failed or cancelled run of a job has a **↻ From failed step** button (signed-in users; `POST /api/runs/<id>/rerun`).
It starts a new run that:

* builds the **same commit** as the original (the agent fetches its sha, even if the branch moved on) with the same params,
* marks the steps that passed as success ("passed in #N") without running them,
* gets their `ctx.upload` files back into the workspace and `ctx.vars` as of the last passed step.

Everything else runs normally, including steps that were skipped because of the failure. Anything a passed step left
outside the workspace and the uploads (a pushed image, a started service, files it never uploaded) is not restored:
a later step that needs a file from an earlier one should `ctx.upload` it.

## Progress panels, step logs and ETA

The run view reads the step logs and shows a progress panel for each `docker build` (BuildKit steps with
done/cached/error and their times, or `Step n/m` of the legacy builder), each Maven build (module n/m of the
reactor, current plugin goal, test counts, reactor summary) and each `nomad job plan`/`nomad job run` (the changed fields as task › block › field, old → new,
evaluation → deployment, desired/placed/healthy per task group) and each `apidog run` or `npx apidog-cli@2 run` (Apidog CLI test scenarios:
requests and assertions passed/failed, current folder and request, failed checks per request, iteration n/m, and the
summary table at the end; keep the default `cli` reporter) and each `terraform plan`/`apply`/`destroy` (resources
to create/update/destroy/replace, the plan counts, then per resource running/done with its time, `Apply complete!`
and the first error; `kit.terraform` runs with `-no-color`). Nothing to configure: `ctx.sh`, `docker_build`,
`kit.maven` and `kit.nomad_deploy` all produce output it recognises. Each step is a block in the run view; its header shows the `when` condition, the image and the time, and the log
button opens its own log below the progress panels (failed and waiting steps open by themselves).

Running steps show their elapsed time against the median of the pipeline's last 10 successful runs
(`GET /api/pipelines/<name>/steptimes?limit=10`), with a warning once a step takes 20 % longer than usual; the run
header shows an ETA (steps of one level run in parallel, so per level the slowest remaining step counts).
Between log milestones the progress bars creep towards the next one (exponentially, never more than 90 % of the gap), so
quiet phases such as an image pull, `mvn test` or waiting for healthy allocations still show movement; the panel
also shows the time since the last output.

## Finding things in logs and flaky tests

**Log search** (page *Runs*, `GET /api/search/logs?q=…[&pipeline=…][&ws=…][&limit=N]`): log lines containing the text
(case-insensitive for ASCII, at least 3 characters) in the newest 500 runs, newest first, up to 100 hits in the UI (`limit`: default 50, at most 200). Logs are
stored masked, so a search never finds a secret value.

**Flaky tests** (Tests summary in the run view's Results lane, `GET /api/pipelines/<name>/flaky`): within the last 30 runs that reported
tests, a case is flaky when its result changed at least twice, or when it failed and passed on the same commit
(typically a re-run). A case that broke once and stayed broken, or was fixed once, is not flaky. Only failing cases are
stored, so a case counts as passed in a run whose report with the same label does not list it.

