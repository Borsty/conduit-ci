# Deployment

Conduit has two parts:

- the **server** (UI, API, database). One instance; it needs no Docker socket and no outbound network.
- one or more **agents** (the SDK in `agent` mode). They need Docker and network access to your repositories,
  registries and deploy targets.

All variants below use the same two images:

| Image | Build | Contents |
|---|---|---|
| `conduit-server` | `docker build -t conduit-server server/` | Python 3.13 alpine, server, UI, default config `/etc/cicd/cicd.yaml` |
| `conduit-agent` | `docker build -t conduit-agent sdk/` | Python 3.13 alpine, docker-cli, git, SDK; entrypoint `python -m cicd agent` |

## How agents run steps (read this once)

The agent container starts step containers as **siblings** through the host's Docker socket. A step container mounts
the checkout with `-v <checkout>:/workspace`, and that path is resolved **on the host**, not inside the agent. So the
agent's work directory must exist under the **same path** on the host and in the agent container:

```
-v /var/lib/cicd-work:/var/lib/cicd-work  -e TMPDIR=/var/lib/cicd-work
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
| `CICD_PORT` | `8000` | published port |
| `CICD_PARALLEL` | `2` | concurrent runs of the agent |

- On first start the server creates the master key and an agent token in the `keys` volume
  (`CICD_CREATE_KEY=1`, `CICD_AGENT_TOKEN_FILE`); the agent reads the token via `CICD_TOKEN_FILE`.
  If the agent starts first, it exits and is restarted by Compose once the token exists.
- `./examples` is mounted at `/repos/examples` for local test jobs. Real jobs use Git URLs.
- To use a config file, mount it and point to it:
  ```yaml
  services:
    server:
      volumes: ["./cicd.yaml:/etc/cicd/cicd.yaml:ro"]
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
  -v /srv/conduit/keys/master.key:/run/cicd/master.key:ro \
  conduit-server
docker exec -i conduit python server.py adduser admin
docker exec conduit python server.py token agent-1      # prints the token once
```

Agent on a build host:

```sh
docker run -d --name conduit-agent --restart unless-stopped \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /var/lib/cicd-work:/var/lib/cicd-work -e TMPDIR=/var/lib/cicd-work \
  -e CICD_TOKEN=<token> \
  conduit-agent --server https://ci.example.com/CICD --parallel 3
```

Add `--nomad` to the agent arguments if it should report the live status of your Nomad clusters
(see [pipelines](pipelines.md#deployments-and-nomad)).

## Nomad

[`deploy/nomad/conduit.nomad.hcl`](../deploy/nomad/conduit.nomad.hcl) runs server and agent as one group:

- `server` task: config rendered from a `template` into `local/cicd.yaml` (`CICD_CONFIG`), OIDC client secret from
  the Nomad Variable `nomad/jobs/conduit` into `secrets/`. Service `cicd` with an HTTP check and Traefik tags.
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
sudo mkdir -p /srv/conduit/data /srv/conduit/keys /var/lib/cicd-work
docker build -t registry.example.com/conduit-server:1.0 server/ && docker push registry.example.com/conduit-server:1.0
docker build -t registry.example.com/conduit-agent:1.0  sdk/    && docker push registry.example.com/conduit-agent:1.0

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

## Reverse proxy

The server is designed to sit behind a TLS-terminating proxy under a path prefix (`/CICD` by default).

- Forward `X-Forwarded-For` (the **rightmost** entry is used for login rate limiting) and `X-Forwarded-Proto`.
- Long-running requests: none; the UI polls. Normal timeouts are fine.
- Traefik file provider example:
  ```yaml
  http:
    routers:
      conduit: { rule: "Host(`ci.example.com`) && PathPrefix(`/CICD`)", service: conduit, tls: { certResolver: le } }
    services:
      conduit: { loadBalancer: { servers: [ { url: "http://10.0.0.10:8000" } ] } }
  ```

## Backups

| What | Where | Note |
|---|---|---|
| Database | `<data_dir>/cicd.db` | SQLite; copy while stopped, or `sqlite3 cicd.db ".backup x.db"` |
| Master key | `master_key_file` | **Separately** from the database. Lost key = lost secrets. |
| Agent token file | `agent_token_file` | Re-creatable: delete it and restart the server (revoke the old token in the UI). |

## Upgrading

Rebuild the images and restart. Database migrations run automatically at start (`ALTER TABLE`, idempotent).
Plain-text secrets from very old versions are encrypted on start.
