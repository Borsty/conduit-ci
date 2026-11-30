# Deployment

Conduit has two parts:

- the **server** (UI, API, database). One instance; it needs no Docker socket and no outbound network.
- one or more **agents** (the SDK in `agent` mode). They need Docker and network access to your repositories,
  registries and deploy targets.

All variants below use one image for server and agent, built from the repository root:
`docker build -t conduit-ci .` (Python 3.13 alpine, server, UI, SDK, docker-cli, git, default config
`/etc/conduit/conduit.yaml`). The command picks the role:

| Command | Role |
|---|---|
| *(none)* or `serve` | Server |
| `agent --server URL …` | Build agent (needs the Docker socket, see below) |
| `adduser`, `token`, `setsecret`, `config`, … | Any other `server.py` command |
| `sh`, `python`, an absolute path | Run as given |

## How agents run steps (read this once)

The agent container starts step containers as **siblings** through the host's Docker socket. A step container mounts
the checkout with `-v <checkout>:/workspace`, and that path is resolved **on the host**, not inside the agent. So the
agent's work directory must exist under the **same path** on the host and in the agent container:

```
-v /var/lib/conduit-work:/var/lib/conduit-work  -e TMPDIR=/var/lib/conduit-work
```

Anything else (a named volume, a different path) makes `/workspace` empty inside the steps.

Mounting the Docker socket gives the agent root on that host. Use a dedicated build host or VM.

## Docker Compose

The repository's [`docker-compose.yml`](../docker-compose.yml) runs server and one agent:

```sh
docker compose up -d --build
docker compose exec -T server python server.py adduser admin    # password on stdin
```

| Variable | Default | |
|---|---|---|
| `CONDUIT_PORT` | `8000` | published port |
| `CONDUIT_PARALLEL` | `2` | concurrent runs of the agent |

- On first start the server creates the master key and an agent token in the `keys` volume
  (`CONDUIT_CREATE_KEY=1`, `CONDUIT_AGENT_TOKEN_FILE`); the agent reads the token via `CONDUIT_TOKEN_FILE`.
  If the agent starts first, it exits and is restarted by Compose once the token exists.
- `./examples` is mounted at `/repos/examples` for local test jobs. Real jobs use Git URLs.
- To use a config file, mount it and point to it:
  ```yaml
  services:
    server:
      volumes: ["./conduit.yaml:/etc/conduit/conduit.yaml:ro"]
  ```
  The environment entries in the compose file still win over the file.

## Plain Docker

Server, hardened (read-only root, unprivileged user, no capabilities):

```sh
mkdir -p /srv/conduit/data /srv/conduit/keys
python3 -c 'import secrets;print(secrets.token_hex(32))' > /srv/conduit/keys/master.key
chown -R 99:100 /srv/conduit && chmod 600 /srv/conduit/keys/master.key

docker run -d --name conduit --restart unless-stopped \
  --user 99:100 --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges:true \
  -p 8000:8000 \
  -v /srv/conduit/data:/data \
  -v /srv/conduit/keys/master.key:/run/conduit/master.key:ro \
  conduit-ci
docker exec -i conduit python server.py adduser admin
docker exec conduit python server.py token agent-1      # prints the token once
```

Agent on a build host:

```sh
docker run -d --name conduit-agent --restart unless-stopped \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /var/lib/conduit-work:/var/lib/conduit-work -e TMPDIR=/var/lib/conduit-work \
  -e CONDUIT_TOKEN=<token> \
  conduit-ci agent --server https://ci.example.com --parallel 3
```

Add `--nomad` to the agent arguments if it should report the live status of your Nomad clusters
(see [pipelines](pipelines.md#deployments-and-nomad)).

## Nomad

[`deploy/nomad/conduit.nomad.hcl`](../deploy/nomad/conduit.nomad.hcl) runs server and agent as one group:

- `server` task: config rendered from a `template` into `local/conduit.yaml` (`CONDUIT_CONFIG`), OIDC client secret from
  the Nomad Variable `nomad/jobs/conduit` into `secrets/`. Service `conduit` with an HTTP check and Traefik tags.
- `agent` task: `poststart` sidecar, host network, reaches the server on `127.0.0.1:8000`, reads the bootstrap token
  from the shared keys directory.
- `count = 1`: SQLite and the in-memory OIDC state are single-instance.

Prerequisites on the Nomad client:

```hcl
plugin "docker" {
  config {
    volumes { enabled = true }      # bind mounts for data, keys, docker.sock, work dir
  }
}
```

```sh
sudo mkdir -p /srv/conduit/data /srv/conduit/keys /var/lib/conduit-work
docker build -t registry.example.com/conduit-ci:1.0 . && docker push registry.example.com/conduit-ci:1.0

nomad var put nomad/jobs/conduit oidc_client_secret=…     # optional, only with SSO
nomad job run \
  -var image_registry=registry.example.com/ -var image_tag=1.0 \
  -var public_url=https://ci.example.com \
  -var oidc_issuer=https://sso.example.com/realms/main \
  deploy/nomad/conduit.nomad.hcl

alloc=$(nomad job allocs -t '{{range .}}{{if eq .ClientStatus "running"}}{{.ID}}{{end}}{{end}}' conduit)
nomad alloc exec -i -task server "$alloc" python server.py adduser admin
```

Pin the job to the host that holds `/srv/conduit` (a `constraint` on `${node.unique.name}`) if you have more than one
client, or replace the bind mounts with a CSI volume for the data. More agents: copy the `agent` task into a separate
group or job with `count = N`, give each a token (`server.py token …`) via a Nomad Variable instead of the shared file.

### Server only

[`deploy/nomad/conduit-server.nomad.hcl`](../deploy/nomad/conduit-server.nomad.hcl) runs just the server, for setups
where the agents live elsewhere (a build VM, on-demand agents the server dispatches, `python -m conduit provision`). It needs a Nomad host volume `conduit`
holding `data/` and `keys/master.key` (owned by 99:100), registers service `conduit` with a router for `-var host=…`,
and sets `CONDUIT_TRUSTED_PROXIES` (default 2: an edge proxy in front of the Traefik that reads the Nomad catalog).

```sh
nomad job run -var host=ci.example.com -var image_tag=1.0 deploy/nomad/conduit-server.nomad.hcl
```

The rollout uses a canary: the new version starts next to the old one and gets no Traefik traffic (`canary_tags`)
until `/api/health` passes. A canary that stays unhealthy is stopped after `progress_deadline` (3 min) and the job
reverts to the last good version (`auto_revert`); `nomad job run` then exits non-zero.

### Agent as its own job

[`deploy/nomad/conduit-agent.nomad.hcl`](../deploy/nomad/conduit-agent.nomad.hcl) runs the build agent as a separate
Nomad job, so Nomad restarts it and a server rollout (often run by a pipeline on this very agent) leaves it alone.
Steps still run as sibling containers on the client's Docker daemon. It needs two host volumes on the client:

```hcl
host_volume "docker-sock"  { path = "/var/run/docker.sock" }   # root on the host: trusted pipelines only
host_volume "conduit-work" { path = "/srv/conduit-work" }      # mounted at the same path, see "How agents run steps"
```

and an agent token in the Nomad Variable only this job can read:

```sh
nomad alloc exec -task server <server alloc> python server.py token nomad-agent   # prints the token once
nomad var put nomad/jobs/conduit-agent token=<token>
nomad job run -var image_tag=1.0 -var server=https://ci.example.com -var work_dir=/srv/conduit-work \
  deploy/nomad/conduit-agent.nomad.hcl
```

The token is rendered to the task's `local/` directory, not `secrets/`: when Nomad itself runs in a container,
`secrets/` is a tmpfs the host's Docker daemon cannot see, and the agent would start without a token. The image is
`conduit-ci` with the command `agent …`; `--nomad` (on by default, `-var 'args=[]'` turns it off) reports the clusters' state.

#### Step containers as Nomad jobs (optional)

With `-var steps_nomad=http://127.0.0.1:4646` the agent starts every step container and every `ctx.service` as a
Nomad batch job `ci-<run>-<n>` (namespace `ci`, meta `conduit_pipeline`, `conduit_run`, `conduit_host`), so builds
show up in the Nomad UI with their CPU and memory. Nomad only starts and stops the containers; commands still go in
with `docker exec`, so the agent must share the Docker daemon with that Nomad client. Off (the default), steps use
`docker run` as before. Setup:

```sh
# client config: plugin "docker" { config { volumes { enabled = true } } }   (workspace bind mount)
nomad namespace apply -description "Conduit build steps" ci
nomad acl policy apply conduit-steps deploy/nomad/acl/conduit-steps.policy.hcl
nomad acl token create -name conduit-steps -policy conduit-steps   # SecretID → key steps_token:
nomad var put -force nomad/jobs/conduit-agent token=<agent token> steps_token=<SecretID>
```

| Agent variable | Default | |
|---|---|---|
| `CONDUIT_STEPS_NOMAD` | empty (off) | Nomad address as the agent sees it |
| `CONDUIT_STEPS_NOMAD_NAMESPACE` | `default` (`ci` in the job file) | |
| `CONDUIT_STEPS_NOMAD_NODE` | empty (`${node.unique.id}` in the job files) | Nomad node ID of the agent; step and service jobs are constrained to it, since the agent reaches their containers through its own Docker daemon. Without it, a cluster with several clients can place a step elsewhere and the step fails after 10 minutes |
| `CONDUIT_STEPS_NOMAD_TOKEN` / `_TOKEN_FILE` | | token with `conduit-steps.policy.hcl` |
| `CONDUIT_STEPS_CPU` / `CONDUIT_STEPS_MEMORY` | 500 MHz / 2048 MB | reservation per container; memory is a hard limit (a step's `memory=` overrides it) |

The environment of a service (it can hold secrets) is stored in a Nomad Variable of its job and rendered with
`env = true`; it is not in the job spec and is deleted with the job. A container that dies fails the step (no
restarts, no rescheduling). At start the agent purges `ci-*` jobs its host left behind.

### Self-update from Git

[`deploy/conduit.pipeline.py`](../deploy/conduit.pipeline.py) lets Conduit deploy itself. Create a job with the
repository's https URL, branch `main`, file `deploy/conduit.pipeline.py` and **Watch branch** on. The server then checks
the branch every `CONDUIT_POLL_INTERVAL` seconds (default 120, smart-HTTP ref lookup, no git binary or webhook needed)
and queues a run for each new commit. The run builds `conduit-ci:<commit>` on an agent that shares the Docker
daemon with the Nomad client, rolls it out as above and fails unless the public `/api/health` reports the new version.
It needs the secrets `NOMAD_ADDR` and `NOMAD_TOKEN` (see below); `host` defaults to the server the agent talks to.

With the build parameter `agent_work_dir` (path of the agent's conduit-work host volume; optional `agent_steps_nomad`)
the last step also updates the permanent agent to the same `conduit-ci:<commit>` image: it runs
`deploy/nomad/conduit-agent.nomad.hcl` with `-detach`, because the agent running the step is the one being replaced.
Commits that don't touch `sdk/` leave the agent alone: the job's meta `sdk_tree` holds the git tree hash of `sdk/`
it was rolled out with, and the step skips the rollout while it matches. On Nomad's stop signal an agent
takes no new runs and exits once its current runs are reported (Nomad kills it after `kill_timeout`, 30 s).

**Publishing to a registry** (step *Publish image*) only runs when a run has the parameter `registry`, so start it by
hand (▶ with parameters) and don't set `registry` as a job default:

| Parameter | |
|---|---|
| `registry` | Repository, e.g. `sebastianjandt/conduit-ci` (Docker Hub) or `ghcr.io/owner/conduit-ci` |
| `version` | Required, e.g. `1.2.0`; the verified image is retagged (no rebuild) and pushed as `<version>` only (no `latest`: it breaks with immutable tags); the UI and `/api/health` of that image show the commit |
| `registry_secret` | Optional *Username / password* secret for `docker login` (Docker Hub: username + access token) |
| `publish_gate` | `false` skips the approval that is asked for before the push |

The login goes into a temporary Docker config that is deleted after the step, so it never stays on the agent.

### Nomad with ACLs

Conduit never needs a management token. Create a policy and a token per purpose
([`deploy/nomad/acl/`](../deploy/nomad/acl/)):

```sh
nomad acl policy apply -description "Conduit deploys" conduit-deploy deploy/nomad/acl/conduit-deploy.policy.hcl
nomad acl token create -name conduit -policy conduit-deploy      # SecretID -> Conduit secret NOMAD_TOKEN
```

| Policy | Rules | For |
|---|---|---|
| `conduit-deploy` | `namespace "*"` write, `host_volume "*"` write | pipelines using `kit.nomad_deploy`, also covers the `--nomad` watcher |
| `conduit-watch` | `namespace "*"` read | an agent that only reports live status |

Store the token as secret `NOMAD_TOKEN` (globally or per workspace) and set it as the cluster's token secret on the
Deployments page; deploys and the watcher both use it from there. Without `host_volume` write, jobs that mount a host
volume (like `conduit-server.nomad.hcl`) are refused with *403 Permission denied*. For a cluster **without** ACLs leave
the token secret empty: Nomad rejects any token that is not a UUID even then.

Traefik's Nomad provider needs a read token as well (`--providers.nomad.endpoint.token=…`; if Traefik gets its static
config from CLI flags, the matching environment variable is ignored).

### Health

`GET /api/health` (public) checks that the database answers, the master key encrypts and decrypts, and the UI is
present. It returns `{"ok", "version", "uptime", "checks"}`, with HTTP 503 if any check fails.

## Reverse proxy

The server is designed to sit behind a TLS-terminating proxy at the root of its own host name (a path prefix works via `base_path`).

- Forward `X-Forwarded-For` (the **rightmost** entry is used for login rate limiting) and `X-Forwarded-Proto`.
- Long-running requests: none; the UI polls. Normal timeouts are fine.
- Traefik file provider example:
  ```yaml
  http:
    routers:
      conduit: { rule: "Host(`ci.example.com`)", service: conduit, tls: { certResolver: le } }
    services:
      conduit: { loadBalancer: { servers: [ { url: "http://10.0.0.10:8000" } ] } }
  ```

### Encryption between agent and server

Agent tokens and every secret a run reads (`GET /api/secrets/NAME`) travel over the agent's connection, so:

- The SDK client **refuses plain `http://`** unless the server is `localhost`/`127.0.0.1`/`::1`, or
  `CONDUIT_ALLOW_HTTP=1` is set (only for a private network where agent and server share a host, as in the
  Compose file). Python verifies the server certificate; there is no switch to turn that off.
- Encrypt **every hop** behind the public TLS endpoint too, if a proxy chain crosses the LAN. With a second proxy
  using a self-signed certificate, pin that certificate on the front proxy instead of skipping verification:
  ```yaml
  http:
    services:
      conduit:
        loadBalancer:
          servers: [ { url: "https://10.0.0.10:8443" } ]
          serversTransport: backend-tls
    serversTransports:
      backend-tls:
        serverName: 10.0.0.10            # must match a SAN of the backend certificate
        rootCAs: [ /etc/traefik/backend.crt ]
  ```
- What stays unencrypted is host-local only: the agent talking to the Nomad API for step jobs
  (`CONDUIT_STEPS_NOMAD` on the Docker bridge of the same host) and `docker exec` environment passing.
  Point `CONDUIT_STEPS_NOMAD` at `https://` with a CA (`SSL_CERT_FILE`) when Nomad is on another machine.

## Agent labels and lost agents

A job with **labels** (job editor, e.g. `arm64, gpu`) only goes to agents that have all of them:
`python -m conduit agent --labels arm64,docker` (or `CONDUIT_AGENT_LABELS`; in the Nomad job add
`"--labels", "…"` to `var.args`). Jobs without labels run on any agent; an agent without labels only takes those.

If an agent stops reporting for `agent_timeout` seconds, its run goes **back into the queue** (attempt 2, log line
`↻ … queued again`) as long as it has not deployed anything or asked for an approval and `requeue_max` (default 2)
is not used up. Otherwise it fails as before. If the lost agent comes back, the server tells it to stop: its events
carry the old attempt number.

## Agents on demand (provisioner)

`python -m conduit provision` starts agents only while runs wait. It polls `GET /api/agent/queue` (any API token)
every `--interval` seconds (default 15) and, when queued runs exceed the free capacity of the agents that already
exist, asks a provider for more, up to `--max` (default 4). The agents it starts run with `agent --idle SEC` and
end themselves after SEC seconds without work. The provisioner never stops an agent, so restarting it is harmless.

```sh
export CONDUIT_TOKEN=…   # agent token
python -m conduit provision --server https://ci.example.com --provider docker --max 3 --opt idle=300
```

| Option | |
|---|---|
| `--provider` | `docker`, `ec2`, or `module:Class` for your own |
| `--agent-server URL` | Server URL as the agents see it, if different (e.g. a Docker network name) |
| `--opt K=V` | Provider options, repeatable. All providers: `idle` (seconds, default 300), `parallel` (runs per agent, default 1) |

**docker**: one `conduit-agent` container per agent on this host, with the Docker socket. Options `image`, `network`,
`work_dir` (default `/var/lib/conduit-work`, mounted at the same path), `volume` (one extra mount), `token_env`.
The token is passed to the container by variable name, never on the command line.

**ec2**: one instance per agent through the AWS CLI (`aws` must be installed and configured where the provisioner
runs). Needs an AMI with Docker, git, Python 3 and the SDK (`sdk_dir`, default `/opt/conduit/sdk`) and an instance
profile allowed to read the agent token from SSM Parameter Store (`token_param`, default `/conduit/agent-token`,
SecureString). The token is never in the user data. The instance powers off when the agent ends and is started with
`InstanceInitiatedShutdownBehavior=terminate`. Options: `ami` (required), `instance_type` (default `t3.large`),
`spot` (default `1`, one-time Spot), `subnet`, `security_group`, `key_name`, `instance_profile`, `region`, `tag`
(default `conduit-agent`; instances are counted by this tag). **Not yet tested against AWS.**

**nomad**: one dispatched instance of the parameterized batch job `deploy/nomad/conduit-agent-ondemand.nomad.hcl`
per agent. It runs `agent --idle` and ends itself, which completes the batch job, so nothing is stopped from
outside and no build is killed when the load drops (lowering a service job's `count` would let Nomad pick any
allocation, busy or not). Booting and running instances count as alive. Options: `addr` (default `$NOMAD_ADDR`),
`job` (default `conduit-agent-ondemand`), `namespace`, `token_env` (default `NOMAD_TOKEN`; the token needs
`list-jobs`, `read-job` and `dispatch-job`: `deploy/nomad/acl/conduit-provision.policy.hcl`). Set `idle` and `parallel` with `-var` on the job file; `--opt parallel=` must match.
The agent token goes into `nomad/jobs/conduit-agent-ondemand` (dispatched jobs read their parent job's variables).
Each instance gets its own name (`CONDUIT_AGENT_NAME`, host name plus allocation id), because agents on one host
would otherwise share a name. Clients without the `docker-sock`/`conduit-work` host volumes but with
`docker.volumes.enabled`: `-var mounts=bind` uses Docker bind mounts instead. **Not yet run against a real cluster.**

```sh
nomad job run -var image_tag=… -var server=https://ci.example.com -var work_dir=/srv/conduit-work \
  deploy/nomad/conduit-agent-ondemand.nomad.hcl
NOMAD_TOKEN=… python -m conduit provision --server https://ci.example.com --provider nomad --max 4 --opt parallel=1
```

On Nomad the server can do this itself, without a provisioner process: see the next section.

### Agents on demand, dispatched by the server (Nomad)

With `ondemand.nomad_addr` set ([configuration](configuration.md#ondemand-build-agents-on-nomad-dispatched-by-the-server-optional)),
the server runs the `nomad` provider's logic in a thread: every `interval` seconds it compares the queue with the live
instances of `conduit-agent-ondemand` and dispatches the difference, up to `max`. A run that is queued is picked up
within `interval` plus the agent's start. Setup on the cluster:

```sh
nomad acl policy apply -description "Conduit on-demand agents" conduit-provision deploy/nomad/acl/conduit-provision.policy.hcl
nomad acl token create -name conduit-ondemand -policy conduit-provision          # SecretID → the server's settings
nomad var put nomad/jobs/conduit-agent-ondemand token=<agent token> [steps_token=<SecretID of conduit-steps>]
nomad job run -var image_tag=… -var server=https://ci.example.com -var work_dir=/srv/conduit-work \
  [-var mounts=bind] [-var steps_nomad=http://127.0.0.1:4646] deploy/nomad/conduit-agent-ondemand.nomad.hcl
# server settings (merges into its existing settings variable; changing it restarts the server):
nomad var get -out json nomad/jobs/conduit   # note the existing keys, `var put -force` replaces all of them
nomad var put -force nomad/jobs/conduit <existing keys…> CONDUIT_ONDEMAND_NOMAD=http://<a Nomad node>:4646 \
  CONDUIT_ONDEMAND_NOMAD_TOKEN=<SecretID> CONDUIT_ONDEMAND_MAX=4
```

The server logs `ondemand: dispatching conduit-agent-ondemand on … while runs wait` at start and one line per
dispatch; a Nomad error is logged once (and again when it changes), not every round.

The queue reports `ready`, the queued runs the concurrency limits (`max_runs`, a job's max. parallel runs) would
hand out now; providers start agents for those only.

Own provider: subclass `conduit.provision.Provider`, implement `alive() -> int` (agents that exist, including booting
ones) and `launch(count) -> list[str]`, and pass `--provider mypkg.mod:MyProvider`.

An agent that dies mid-run (Spot interruption, OOM) is noticed by the server: after `agent_timeout` (120 s) without a sign of life the run is marked failed.

## Monitoring (Prometheus)

`GET /api/metrics` serves the Prometheus text format. It needs an API token; give the scraper its own one without
secret access: `python server.py token prometheus -` (printed once).

```yaml
scrape_configs:
  - job_name: conduit
    scheme: https
    metrics_path: /api/metrics
    authorization: {credentials_file: /etc/prometheus/conduit.token}
    static_configs: [{targets: ["ci.example.com"]}]
```

Series: `conduit_runs{pipeline,status}`, `conduit_queue_length`, `conduit_queue_oldest_seconds`, `conduit_running`,
`conduit_last_run_{duration_seconds,success,finished_timestamp_seconds}{pipeline}`, `conduit_tests{pipeline,result}`
(newest run with a test report), `conduit_http_{connections,in_flight}`, `conduit_streams`,
`conduit_agent_{streams,last_seen_timestamp_seconds}{agent}`, `conduit_start_timestamp_seconds`. Run counts come from
the database, so retention lowers them; alert on `conduit_last_run_success == 0` or a growing queue age, not on rates.

## Backups

| What | Where | Note |
|---|---|---|
| Database | `<data_dir>/conduit.db` | SQLite; copy while stopped, or `sqlite3 conduit.db ".backup x.db"` |
| Master key | `master_key_file` | **Separately** from the database. Lost key = lost secrets. |
| Run archive | `retention.archive` | Old runs after cleanup ([retention](configuration.md#retention-cleanup-of-old-runs-optional)); a directory archive belongs in the backup too. |
| Agent token file | `agent_token_file` | Re-creatable: delete it and restart the server (revoke the old token in the UI). |

## Upgrading

Rebuild the images and restart. Database migrations run automatically at start (`ALTER TABLE`, idempotent).
Plain-text secrets from very old versions are encrypted on start.
