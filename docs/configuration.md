# Configuration

The server reads its settings from three places, highest priority first:

1. **Environment variables** (`CONDUIT_*`, `PORT`)
2. **YAML file**: `$CONDUIT_CONFIG`, otherwise `/etc/conduit/conduit.yaml` if it exists
3. **Built-in defaults**

So the YAML file holds the static, reviewable configuration, and the environment overrides single values per
deployment (a port, a public URL, an OIDC issuer for staging). Show the effective result and where each value came from:

```sh
python server.py config
docker compose exec server python server.py config
```

```
server.port                  PORT                           8000                     [file]
server.base_path             CONDUIT_BASE                      /ci                      [env]
oidc.allowed                 CONDUIT_OIDC_ALLOWED              admins,devs              [env]
…
```

Rules:

- Unknown keys are an error and stop the server (typos are not silently ignored).
- Booleans may be `true`/`false` in YAML; the environment uses `1`/`0`. Lists (`oidc.allowed`) are YAML lists or
  comma-separated strings in the environment.
- **No secrets in the file.** Use the `*_file` keys and mount the secret files (Docker secrets, Nomad `secrets/`,
  Kubernetes secrets). The YAML file is meant to be committed.
- The Docker image ships `/etc/conduit/conduit.yaml` with container defaults (`/data`, `/run/conduit/master.key`, port 8000).
  Mounting your own file there or setting `CONDUIT_CONFIG` replaces it as a whole.

A fully commented template: [`deploy/conduit.example.yaml`](../deploy/conduit.example.yaml).

## Options

### `server`

| Key | Env | Default | Meaning |
|---|---|---|---|
| `port` | `PORT` | `8000` | HTTP port. The image's `HEALTHCHECK` assumes 8000 and an empty base path; change it too if you change these. |
| `base_path` | `CONDUIT_BASE` | `""` (root) | Optional path prefix of UI and API, e.g. `/ci`. |
| `public_url` | `CONDUIT_PUBLIC_URL` | derived | External URL **without** the base path, e.g. `https://ci.example.com`. Used for the OIDC redirect and **required for the step token issuer** ([Cloud access](cloud-auth.md)): without it the issuer is off. If unset, built from `X-Forwarded-Proto` and `Host`. |
| `data_dir` | `CONDUIT_DATA` | `./data` (image: `/data`) | SQLite database. On NFS the server uses `journal_mode=DELETE`; run one instance only. |
| `max_streams` | `CONDUIT_MAX_STREAMS` | `64` | Max. concurrent live streams (SSE): run views plus one per connected agent. |
| `agent_timeout` | `CONDUIT_AGENT_TIMEOUT` | `120` | Seconds without a sign of life from its agent before a running run is marked failed. |
| `verify_timeout` | `CONDUIT_VERIFY_TIMEOUT` | `900` | Seconds an agent with `--nomad` has to verify the deploy of a lost run before it counts as unverified. |
| `trusted_proxies` | `CONDUIT_TRUSTED_PROXIES` | `1` | Reverse proxies in front of the server that append to `X-Forwarded-For` (e.g. `2` for an edge Traefik plus one on the Nomad node). The client IP for the login lockout is the N-th entry from the right. |
| `trigger_depth` | `CONDUIT_TRIGGER_DEPTH` | `3` | Max. length of a `ctx.trigger` chain (release → service → …). A job that already ran earlier in the same chain is refused, so pipelines cannot trigger each other in a loop. |
| `requeue_max` | `CONDUIT_REQUEUE_MAX` | `2` | Attempts of a run whose agent was lost. A lost run goes back into the queue only if it has not deployed or asked for an approval yet; otherwise, or after the last attempt, it fails. `1` = never re-queue. |
| `max_runs` | `CONDUIT_MAX_RUNS` | `0` | Runs at once over all agents (`0` = no limit). Per job: "Max. parallel runs" in the job settings. Runs over a limit wait in the queue, in order. |
| `insecure_cookie` | `CONDUIT_INSECURE_COOKIE` | `false` | `true` drops the `Secure` cookie flag. Only for plain-HTTP development. |

### `retention` (cleanup of old runs, optional)

Off by default: every run is kept. With `keep_runs` and/or `keep_days` set, the server checks once an hour (and at
start) and removes finished runs with their log, artifacts, deployments and approvals. Both rules can be combined;
a run goes when **either** says so.

| Key | Env | Default | Meaning |
|---|---|---|---|
| `keep_runs` | `CONDUIT_KEEP_RUNS` | `0` | Finished runs kept per pipeline (newest first). `0` = no limit. |
| `keep_days` | `CONDUIT_KEEP_DAYS` | `0` | Finished runs older than this many days are removed. `0` = no limit. |
| `archive` | `CONDUIT_ARCHIVE` | – | Archive each run before deleting it: `file:///data/archive` or `s3://bucket/prefix`. Empty: delete without archive. |
| `s3_endpoint` | `CONDUIT_S3_ENDPOINT` | AWS | S3 API URL for other providers, e.g. `https://minio.example:9000`, `https://fsn1.your-objectstorage.com`. Path-style requests. |
| `s3_region` | `CONDUIT_S3_REGION` | `us-east-1` | Region used for signing (AWS: the bucket's region). |
| `s3_key_secret` | `CONDUIT_S3_KEY_SECRET` | `S3_ACCESS_KEY_ID` | Name of the **Conduit secret** holding the access key ID. |
| `s3_secret_secret` | `CONDUIT_S3_SECRET_SECRET` | `S3_SECRET_ACCESS_KEY` | Name of the Conduit secret holding the secret access key. |

Always kept: unfinished runs, the newest successful run of each pipeline, runs whose deployment is the current one
of a Nomad job, and deploys still waiting for verification. If archiving fails (target down, 403), nothing is
deleted and the next hourly pass tries again.

Each archived run is one file `<prefix>/<pipeline>/<number>-<run id>.json.gz`: `{"format": "conduit-run/1",
"run": {...}, "events": [...], "artifacts": [...], "deployments": [...], "approvals": [...]}`. The S3 credentials
need `PutObject` on the prefix only. Set them like any secret (Secrets page, or
`python server.py setsecret S3_SECRET_ACCESS_KEY`).

```yaml
retention:
  keep_runs: 50
  keep_days: 90
  archive: s3://conduit-archive/runs
  s3_endpoint: https://fsn1.your-objectstorage.com
  s3_region: fsn1
```

Preview and run by hand: `python server.py cleanup --dry-run`, `python server.py cleanup`. SQLite does not shrink
the file by itself; run `VACUUM` while the server is stopped after a large first cleanup.

### `artifacts` (files of runs)

Files a run keeps: `ctx.upload(...)` and the report files of `ctx.test_report(...)`. They are stored by their
SHA-256, so identical files in many runs (and a re-run that takes over the files of the steps it skips) are stored
once. Retention deletes them with the run; an object goes when the last run referencing it is gone. Archives
(`retention.archive`) contain the artifact rows, not the files.

| Key | Env | Default | Meaning |
|---|---|---|---|
| `store` | `CONDUIT_ARTIFACTS` | `<data_dir>/artifacts` | `file:///dir` or `s3://bucket/prefix` (S3 settings of `retention.s3_*`; the keys then also need `GetObject` and `DeleteObject`). |
| `max_mb` | `CONDUIT_ARTIFACT_MAX_MB` | `200` | Largest single file. Uploads to S3 pass through the server's memory. |

### `hooks` (GitHub webhooks and commit status, optional)

A job gets a webhook under *Jobs → edit → Webhook*: the server shows URL and secret **once** (rotate = new secret,
the old one stops working). In GitHub: *Settings → Webhooks*, payload URL `<public_url><base_path>/hooks/github/<job id>`,
content type `application/json`, the secret, event *Just the push event*.

A push only starts a run if every gate passes, in this order (the reply says which one refused): the job has a
webhook; the `X-Hub-Signature-256` HMAC is valid; the delivery ID was not seen before (replays); the event is
`push`; the repository is the job's; the branch is the job's `ref` (no tags, no deletions); the head commit has no
`[skip ci]`, `[ci skip]`, `[no ci]`, `[skip conduit]`; the sender is not in `ignore_senders`; that commit was not
built already (also not by polling); no run of the job is still queued; fewer than `max_runs` webhook runs in the
last hour. Pushes made by a pipeline itself (version bumps, deploys) should carry `[skip ci]` or come from an
ignored account.

| Key | Env | Default | Meaning |
|---|---|---|---|
| `max_runs` | `CONDUIT_HOOK_MAX_RUNS` | `6` | Webhook runs per job and hour; more pushes get 429. |
| `ignore_senders` | `CONDUIT_HOOK_IGNORE_SENDERS` | – | Comma-separated GitHub logins whose pushes never start a run (bots). |
| `status_secret` | `CONDUIT_GITHUB_STATUS_SECRET` | `GITHUB_STATUS_TOKEN` | Name of the **Conduit secret** with a GitHub token (fine-grained: *Commit statuses: write*). If set, every run of a GitHub repository reports `conduit/<pipeline>` as pending/success/failure on its commit, linking to the run (needs `public_url`). |

### `notify` (failure and recovery, optional)

A message goes out when a run fails and when a pipeline is green again after a failure, not for every success.
The target URL is the Conduit secret named by `secret` (a workspace secret `ws/NOTIFY_URL` wins over the global
one), so webhook URLs stay encrypted.

| Key | Env | Default | Meaning |
|---|---|---|---|
| `secret` | `CONDUIT_NOTIFY_SECRET` | `NOTIFY_URL` | Name of the Conduit secret holding the URL. Not set = no notifications. |
| `format` | `CONDUIT_NOTIFY_FORMAT` | `json` | `json` (POST `{event, title, text, url, run, pipeline, number, status, commit}`), `slack` (incoming webhook; Mattermost and Rocket.Chat too) or `ntfy` (e.g. `https://ntfy.sh/<topic>`). |

### `ondemand` (build agents on Nomad, dispatched by the server, optional)

While runs wait beyond the free capacity of the live agents, the server dispatches the parameterized job
[`deploy/nomad/conduit-agent-ondemand.nomad.hcl`](../deploy/nomad/conduit-agent-ondemand.nomad.hcl), one instance per
agent. Each instance runs `agent --idle` and ends itself; the server never stops one, so a restart of the server kills
no build. Details: [deployment](deployment.md#agents-on-demand-dispatched-by-the-server-nomad).

| Key | Env | Default | Meaning |
|---|---|---|---|
| `nomad_addr` | `CONDUIT_ONDEMAND_NOMAD` | empty (off) | Nomad address as the server reaches it, e.g. `http://10.0.0.10:4646` (any client or server of the cluster). |
| `nomad_token_file` | `CONDUIT_ONDEMAND_NOMAD_TOKEN_FILE` | | File with the Nomad token (`deploy/nomad/acl/conduit-provision.policy.hcl`). Or the token itself in `CONDUIT_ONDEMAND_NOMAD_TOKEN` (environment only, e.g. from the Nomad Variable `nomad/jobs/conduit`). |
| `job` | `CONDUIT_ONDEMAND_JOB` | `conduit-agent-ondemand` | The parameterized job. |
| `namespace` | `CONDUIT_ONDEMAND_NAMESPACE` | `default` | Its namespace. |
| `max` | `CONDUIT_ONDEMAND_MAX` | `4` | At most this many instances alive (booting ones count). |
| `parallel` | `CONDUIT_ONDEMAND_PARALLEL` | `1` | Runs per instance; must match the job's `-var parallel`. |
| `interval` | `CONDUIT_ONDEMAND_INTERVAL` | `10` | Seconds between two checks of the queue. |

### `workspaces` (optional)

Workspaces group pipelines, secrets and Nomad clusters (one per app or group of microservices). They are defined
here, not in the UI: users only pick one in the menu, and a new pipeline lands in the workspace that is selected.

```yaml
workspaces:
  default: Standard      # name (a-z, 0-9, _-) → title; leave `default` out to hide it
  shop: Webshop
```

Env: `CONDUIT_WORKSPACES="default=Standard,shop=Webshop"`. Not set = the workspaces in the database stay as they are.
At startup listed workspaces are created or retitled; unlisted ones are removed when empty and kept (with a warning in
the log) while they still have pipelines, clusters or secrets.

Leaving `default` out hides it from the menu, the overview and the MCP server, and new pipelines without a workspace
go to the first listed one. It stays visible (with a warning) while it still holds pipelines or clusters: move them
first (pipeline editor). Global secrets are not part of any workspace and keep working.

A workspace can also carry an approval policy (long form):

```yaml
workspaces:
  test: Test
  prod:
    title: Production
    approvers: [alice, "group:ops", "role:admin"]   # who may decide ctx.approve in this workspace
    auto_approve: false                             # may pipelines approve themselves (ctx.approve(auto=…))?
```

- `approvers`: user names (local, or `sso:name`), `role:<admin|dev|viewer>`, or `group:<name>` (groups/roles from
  the OIDC token, refreshed on every SSO login). Empty = any user who is not a viewer, as before. Others get 403.
- `auto_approve`: default `true` without approvers, `false` with approvers. When refused, the approval waits for a
  human and its message says so.

As env: `CONDUIT_WORKSPACES` also takes JSON, e.g. `{"test":"Test","prod":{"title":"Production","approvers":["alice"]}}`.

### `security`

| Key | Env | Default | Meaning |
|---|---|---|---|
| `master_key_file` | `CONDUIT_MASTER_KEY_FILE` | `<data_dir>/master.key` (image: `/run/conduit/master.key`) | 64 hex chars (32 bytes) that encrypt all secrets. Keep it **apart** from the database and back it up separately. |
| `create_master_key` | `CONDUIT_CREATE_KEY` | `false` | `true`: generate the key file on first start if missing. With `false` and an explicit `master_key_file`, a missing key stops the server (no silent plain-text fallback). |
| `audit_days` | `CONDUIT_AUDIT_DAYS` | `180` | Days the audit log (secret reads by tokens, secret/token/user changes; admin page *Audit*) is kept. No IP addresses are stored. |
| `agent_token_file` | `CONDUIT_AGENT_TOKEN_FILE` | – | If set and the file does not exist, the server creates an API token named `agent-docker` and writes it there (mode 0600). Used to bootstrap a bundled agent. |

Generate a key yourself: `python3 -c 'import secrets; print(secrets.token_hex(32))' > master.key && chmod 600 master.key`.
Rotate: `python server.py rotate-key new.key`, then replace the file.

### `oidc` (single sign-on, optional)

Enabled when `issuer` and `client_id` are both set; the login page then shows an extra button ("Sign in with <label>").

| Key | Env | Default | Meaning |
|---|---|---|---|
| `issuer` | `CONDUIT_OIDC_ISSUER` | – | Issuer URL, for Keycloak `https://<host>/realms/<realm>`. Discovery via `/.well-known/openid-configuration`. |
| `client_id` | `CONDUIT_OIDC_CLIENT_ID` | – | Client ID. |
| `client_secret_file` | `CONDUIT_OIDC_CLIENT_SECRET_FILE` | – | File containing the client secret. Alternatively the env var `CONDUIT_OIDC_CLIENT_SECRET` (not available in YAML on purpose). Omit for a public client (PKCE is always used). |
| `allowed` | `CONDUIT_OIDC_ALLOWED` | – | Groups or roles; a user needs at least one. Empty = everyone who can log in to the realm. Checked against the `groups` claim, `realm_access.roles` and `resource_access.*.roles`. |
| `label` | `CONDUIT_OIDC_LABEL` | `Keycloak` | Text of the login button. |
| `password_login` | `CONDUIT_OIDC_PASSWORD_LOGIN` | `true` | `false` hides the password form and rejects `/api/login` (SSO only). Keep one local admin around for emergencies by leaving it on until SSO works. |

| `default_role` | `CONDUIT_OIDC_DEFAULT_ROLE` | `viewer` | Role an SSO user gets on first login (`admin`, `dev`, `viewer`). Admins change it later on the *Admin* page. |

SSO users appear as `sso:<preferred_username>`. The prefix keeps a Keycloak
account named `admin` from becoming the local `admin`.

#### Keycloak setup

1. Clients → *Create client*: type OpenID Connect, ID `conduit`, *Client authentication* on (confidential) or off (public),
   *Standard flow* on, everything else off.
2. *Valid redirect URIs*: `https://ci.example.com/api/oidc/callback` (your `public_url` + `base_path`).
3. Credentials tab → copy the secret into the file named by `client_secret_file`.
4. For group-based access: Client scopes → `conduit-dedicated` → *Add mapper* → *Group Membership*, claim name `groups`,
   *Full group path* off, *Add to ID token* on. Then `allowed: [conduit-users]`. Realm or client roles work without a mapper.

How it works: Authorization Code flow with PKCE (S256), `state` bound to the browser by a short-lived cookie, `nonce`
checked. The ID token is taken directly from the token endpoint over TLS and checked for issuer, audience, `azp`,
expiry and nonce (OIDC Core 3.1.3.7 allows skipping the signature check in this case). Pending logins live in memory
for 10 minutes, so a restart during a login asks the user to try again.

## Agent (SDK) settings

The agent and CLI are configured by flags and environment, not by the YAML file:

| Setting | Source |
|---|---|
| Server URL | `--server`, `CONDUIT_SERVER`, or `~/.config/conduit/config.json` (written by `python -m conduit login`) |
| Token | `--token`, `CONDUIT_TOKEN`, the config file, or `CONDUIT_TOKEN_FILE` (path to a file with the token) |
| Work directory | `TMPDIR` (checkouts go to `$TMPDIR/conduit-*`) |
| Parallel runs | `--parallel N` (default 3) |
| Nomad status reporting | `--nomad [SECONDS]` |
| Labels | `--labels a,b` or `CONDUIT_AGENT_LABELS`; the agent only takes jobs whose labels it all has |
| Idle exit | `--idle SECONDS`: exit after that long without a run (agents started on demand) |
| Agent name | `CONDUIT_AGENT_NAME` (default: host name). Must differ between agents on one host |
| Step containers as Nomad jobs | `CONDUIT_STEPS_NOMAD`, `CONDUIT_STEPS_NOMAD_NAMESPACE`, `CONDUIT_STEPS_NOMAD_NODE`, `CONDUIT_STEPS_NOMAD_TOKEN[_FILE]`, `CONDUIT_STEPS_CPU`, `CONDUIT_STEPS_MEMORY` |
| Agents on demand | Nomad: the server dispatches them (`ondemand` above). Docker/EC2: `python -m conduit provision --provider docker\|ec2 --max N --opt k=v` ([deployment](deployment.md)) |
| Local secrets | `CONDUIT_SECRET_<NAME>` overrides `ctx.secret("NAME")` |
| Local approvals | `CONDUIT_APPROVE=1` auto-approves `ctx.approve()` in runs without a server |

## Examples

Development, everything in `./data`, plain HTTP:

```sh
cd server && CONDUIT_INSECURE_COOKIE=1 PORT=8811 python3 server.py serve
```

Production with a committed config and one override per environment:

```yaml
# /etc/conduit/conduit.yaml
server:
  public_url: https://ci.example.com
security:
  master_key_file: /run/secrets/conduit_master_key
oidc:
  issuer: https://sso.example.com/realms/main
  client_id: conduit
  client_secret_file: /run/secrets/conduit_oidc
  allowed: [ci-users]
```

```sh
CONDUIT_OIDC_ISSUER=https://sso-staging.example.com/realms/main python server.py serve
```
