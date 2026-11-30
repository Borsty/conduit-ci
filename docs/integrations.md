# Integrations

## CLI

`python -m conduit <command>` (set `PYTHONPATH` to `sdk/`):

| Command | |
|---|---|
| `run [file] [-s STEP]… [-p K=V]… [--no-docker] [--report] [--offline]` | Run a pipeline locally |
| `steps [file]` | List steps |
| `login SERVER TOKEN` | Store server URL and token in `~/.config/conduit/config.json` (mode 0600) |
| `agent [--parallel N] [--nomad [SEC]] [--once] [--idle SEC] [--no-docker]` | Work off queued runs; `--idle` ends the agent after SEC s without a run |
| `provision --provider docker\|ec2\|mod:Class [--max N] [--opt K=V]…` | Start agents on demand, see [Deployment](deployment.md#agents-on-demand-provisioner) |

Server administration (`python server.py <command>`, inside the container `docker exec … python server.py …`):

| Command | |
|---|---|
| `serve` | Start the server (default) |
| `config` | Show the effective configuration and the source of each value |
| `adduser NAME [admin\|dev\|viewer]` | Create a user or reset the password (password on stdin, min. 12 characters); role default `admin` |
| `token NAME` | Create an API token; printed once |
| `setsecret NAME` | Store a secret (value on stdin) |
| `rotate-key NEW_KEY_FILE` | Re-encrypt all secrets (and the OIDC signing keys) with a new master key |
| `idp-rotate` | New OIDC signing key for step tokens; the previous one stays published ([Cloud access](cloud-auth.md)) |

## Roles

Global roles, set per user on the **Admin** page (admins only) or with `server.py adduser NAME ROLE`:

| Role | May |
|---|---|
| `admin` | Everything: users and roles, API tokens, monitor link, secrets, config view |
| `dev` | Create/edit jobs and clusters, start, cancel, approve runs |
| `viewer` | Read only (and change the own password) |

The server enforces this; the UI only hides buttons. Users that existed before roles were introduced are `admin`.
The last admin can't be demoted or deleted. Endpoints: `GET /api/users`, `PUT /api/users/<name>` (`{role, password}`),
`DELETE /api/users/<name>`, `POST /api/me/password` (`{old, new}`), `GET /api/config` (read-only; values from
YAML/env are never editable in the UI).

## API tokens

Create tokens under **Agents & Tokens** in the UI or with `server.py token <name> [scope] [trigger]`. Only the
SHA-256 hash is stored. Send them as `Authorization: Bearer conduit_…`. A token can claim runs, report events, read
runs and logs and use the MCP endpoint; it starts pipelines only within its trigger scope (below).

Which **secrets** it may read is its scope: comma-separated names or globs (`NOMAD_*,DOCKER_TOKEN`), `*` for all
(default, also for tokens created before scopes existed) or `-` for none. The scope applies to the secret's name,
global and workspace secrets alike. A refused read answers 403. Give agents of different teams their own token
with only their secrets; a laptop token for `--report` usually needs none.

Which **pipelines it may start** is its trigger scope: comma-separated pipeline names or globs (`app-*,release`),
`*` for all, `-` for none (default, also for tokens created before this existed). It applies to
`POST /api/jobs/<id>/trigger`, `python -m conduit trigger` and the MCP tool `trigger_pipeline`; outside it they
answer 403 (MCP: a tool error). Runs started by a token show `<token> (token)` as their starter, source `api`.
Re-runs and approvals stay with signed-in users.

```sh
python -m conduit trigger release -p version=1.4.0 --wait   # exit code 0 only if the run succeeded
curl -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"params": {"version": "1.4.0"}}' https://ci.example.com/api/jobs/<job id>/trigger
```

Every secret read by a token (allowed or denied, with run and workspace), every secret set/delete, token
create/delete and user create/role/password/delete is written to the **audit log** (Admin page, `GET /api/audit`,
kept `security.audit_days`). It holds names, never values or IP addresses.

The browser UI uses a session cookie (`HttpOnly`, `SameSite=Strict`); write requests additionally need the header
`X-Conduit: 1` (CSRF protection).

## Agent protocol (overview)

| Call | |
|---|---|
| `GET /api/agent/queue` | `{queued, starting, running}` run counts, for provisioners |
| `POST /api/agent/claim` | Returns the oldest queued run (`run`, `repo`, `ref`, `file`, `params`, `workspace`) or nothing |
| `GET /api/agent/stream?host=` | Live channel (SSE): `job` (queued runs changed, claim now), `cancel` (ids of this agent's runs to abort) |
| `POST /api/runs/<id>/events` | Steps, log lines, widgets, status changes, artifacts, deployments; answers `{"cancel": bool}` |
| `GET /api/runs/<id>/stream` | Server-Sent Events for watching a run, see below |
| `POST /api/trigger` | Start a job (used by `ctx.trigger`) |
| `GET /api/clusters`, `POST /api/clusters/<name>/status` | Nomad live status (agents with `--nomad`) |

Agents talk HTTP only and always start the connection. Data goes up as POSTs; the server pushes the rare signals
down the agent stream. Without the stream (proxy, old server) the agent polls the claim every 5 s and learns about
aborts from the events answer. **Lost agents:** the agent posts at least every 3–5 s while it works on a run (also
while cloning); an open stream does not count, because behind proxies a dead agent's stream can look open. A run without one for `CONDUIT_AGENT_TIMEOUT` (120 s) is marked failed ("agent lost"). It is not
re-queued, because a step may already have deployed something.

**Connection capacity** (Admin page, `GET /api/admin/capacity`, admins only): open connections (= HTTP threads,
one per connection), requests in flight, streams in use against `max_streams`, requests/s, each as average and peak
over 5 min, 1 h and 24 h, plus the agents with their live channel and last sign of life. Sampled every 5 s, in memory
only, so it starts empty after a restart. A closed stream is noticed at the next keepalive (up to 30 s).

**Pause instead of invisible work:** an agent that cannot report for 30 s (`CONDUIT_PAUSE_AFTER`) freezes the run:
`docker pause` on its containers, `SIGSTOP` on host commands, no new steps. Once the server answers again it either
continues (`docker unpause`, `SIGCONT`) or, if the run was aborted or marked lost meanwhile, removes everything.
Events of a run the server has already finished are not applied. After an hour offline
(`CONDUIT_GIVE_UP_AFTER`) the agent aborts the run itself. `docker build` is not paused (BuildKit runs in the daemon).

**Deploys are acknowledged:** `ctx.deployed` (and `nomad_deploy`) waits until the server has stored the deploy event
and only then runs `nomad job run`; without an acknowledgement the step fails and nothing is deployed. If the agent is
lost after the acknowledgement, the deployment is marked *pending* and the next report of an agent with `--nomad`
settles it: *verified* when the job runs the image and its Nomad deployment is successful, *failed* when that
deployment failed, *unverified* after `CONDUIT_VERIFY_TIMEOUT` (900 s). The verdict appears in the run log
("agent lost, deploy of X verified by …") and on the Deployments page. Without a recorded image it cannot be verified.

Repositories are cloned with `git clone --depth 1 --branch <ref>`; an absolute path without `.git` is copied instead
(handy for local experiments).

## Watching a run live (SSE)

`GET <base>/api/runs/<id>/stream?after=<seq>` (cookie or Bearer token) is a `text/event-stream`:

| Event | Data |
|---|---|
| `events` | JSON list of new run events; the SSE `id` is the last `seq`, so a reconnect with `Last-Event-ID` resumes without gaps |
| `run` | `{"run", "approvals", "kids"}`, sent whenever any of them changes |
| `end` | The run and all runs it triggered are finished; the server closes the stream |

Writes wake the streams immediately (no polling inside the server); idle streams get a `: keepalive` comment every
15 seconds. Each stream holds one server thread, so they are capped (`CONDUIT_MAX_STREAMS`, default 64); beyond that the
server answers 503 and the UI falls back to polling every 1.5 s. Proxies must not buffer the response (the server sends
`X-Accel-Buffering: no`; Traefik streams by default).

```sh
curl -N -H "Authorization: Bearer $TOKEN" https://ci.example.com/api/runs/<id>/stream
```

## MCP server

The server speaks the Model Context Protocol (Streamable HTTP, JSON responses) at `POST <base>/mcp`, authenticated
with an API token. Example for Claude Code:

```sh
claude mcp add --transport http conduit https://ci.example.com/mcp \
  --header "Authorization: Bearer <token>"
```

Tools: `list_workspaces`, `list_pipelines`, `list_runs`, `get_run`, `get_run_log`, `list_deployments`,
`list_secrets` (names only), `trigger_pipeline` (only within the token's trigger scope), `cancel_run` (queued runs
only).

Deliberately missing: reading secret values, granting approvals, creating or deleting anything.
Requests with a foreign `Origin` header are rejected.

## Web UI

- **Home** (default page): runs and failures in the last 24 h, success rate and median build time over 7 days,
  running/queued runs, agents active (tokens used in the last 2 minutes), runs per day for 14 days, failing pipelines and
  recent runs. Follows the workspace picker. Data: `GET /api/home?ws=`.
- **Favourites**: star (☆) pipelines and folder headings on the Pipelines page; they are listed on Home, a folder with
  the status of every pipeline inside it (sub-folders included). Per user (`GET /api/favs`,
  `PUT /api/favs {kind: pipeline|folder, key, on}`, logged-in users only, not API tokens); deleted with the user.
- **Layouts** of the Pipelines page, switched with *Cards | Jenkins* in its header (remembered per browser):
  - *Cards*: cards grouped by folder or tag, with a duration sparkline and the newest run per branch.
  - *Jenkins*: a job table like Jenkins' dashboard: S (status ball, blinks while building), W (weather: share of failures
    in the last 5 finished builds, ☀️ 0 % … ⛈️ 80 %+), last success, last failure, last duration, ▶ build. Folders are rows
    with a breadcrumb. A multibranch job opens its branches table (same columns, ▶ prefills the branch); a branch or a
    single-branch job opens the **stage view**: the last 20 builds × the pipeline's steps, each cell coloured by status
    with its duration, plus average stage times. Links: `#/jk`, `#/jk/f/<folder>`, `#/jk/j/<job id>[/<branch>]`.
- **Workspace picker**: in the sidebar (top bar on phones); one workspace is always selected (`default` at first). The overview of all workspaces is `#/ws`.
- **Secrets page**: scope *All workspaces* or one workspace (that one wins); per secret the last use and the pipelines that read it (link to the run of the last read; reads without a run show the token name).


`<base>/monitor.html` is a full-screen wall display of all pipelines marked with 📺 on their card: failed ones blink,
running ones show the current step and progress against the typical duration; it refreshes every 5 seconds.
For a screen without login, create a **monitor link** under *Agents & Tokens*
(`monitor.html#key=mon_…`). That key can only read `/api/monitor` (status, steps, commit; no logs, no secrets).
Creating a new link invalidates the old one.
