# Conduit server on Nomad, data in a Nomad host volume (no Docker bind mounts needed), reached through a
# Traefik with the Nomad provider. Agents run elsewhere (python -m conduit agent, or conduit-agent.nomad.hcl), or
# as a sidecar in this job: -var agent_work_dir=… (see "Agent sidecar" below).
#
# Prerequisites:
#   * Nomad client config:   host_volume "conduit" { path = "/srv/conduit" }
#     with /srv/conduit/data (database) and /srv/conduit/keys/master.key (back both up!), owned by 99:100.
#   * Image conduit-ci:<image_tag> (Dockerfile in the repo root) on the client (or a registry via image_registry).
#   * A Traefik with the Nomad provider (exposedByDefault=false) in front, e.g. behind an edge Traefik.
#     Fabio (or another router reading Consul) instead: -var service_provider=consul
#     -var 'route_tags=["urlprefix-ci.example.com/"]'
#
# Instance settings (retention, OIDC, …) without changing this file: every CONDUIT_* key of the Nomad Variable
# nomad/jobs/conduit becomes an environment variable of the server, e.g.
#   nomad var put -force nomad/jobs/conduit CONDUIT_KEEP_RUNS=50 CONDUIT_KEEP_DAYS=90 CONDUIT_ARCHIVE=file:///conduit/archive
# Changing the variable restarts the server.
#
# Agent sidecar (optional, -var agent_work_dir=<path>): a build agent as a second task of the server's allocation.
# Nothing to set up for its token: the server creates one on first start in keys/agent.token of the conduit host
# volume, and the agent mounts that volume read-only. The agent reaches the server through its public URL.
#   * Docker socket and workspaces as in conduit-agent.nomad.hcl: host volumes "docker-sock" and "conduit-work"
#     (agent_mounts=host_volume) or Docker bind mounts (agent_mounts=bind, client needs docker.volumes.enabled);
#     agent_work_dir is the same path inside the agent and on the host.
#   * Step containers as Nomad jobs (agent_steps_nomad=<Nomad address>): the token goes into this job's Variable,
#     key steps_token: nomad var put -in=json nomad/jobs/conduit (keep the CONDUIT_* keys in it; steps_token is
#     not CONDUIT_*, so the server never sees it).
#   * The agent shares the allocation's life: a server update or restart stops it, and Nomad kills it after
#     kill_timeout (capped by the client's max_kill_timeout, 30 s by default), so long runs are lost then
#     ("agent lost"). For long builds, run conduit-agent.nomad.hcl as its own job instead.
#   * Self-update: deploy/conduit.pipeline.py does not pass the agent_* variables, so its rollout drops the
#     sidecar. Use the sidecar only where this job is deployed by hand.
#
# Self-update: deploy/conduit.pipeline.py builds and rolls out this job from Git.
# Run:  nomad job run -var host=ci.example.com -var image_tag=… deploy/nomad/conduit-server.nomad.hcl
#       sidecar: … -var agent_work_dir=/srv/conduit-work [-var agent_mounts=bind] [-var agent_steps_nomad=https://…]

variable "image_registry" {
  type    = string
  default = ""
}

variable "image_tag" {
  type    = string
  default = "latest"
}

variable "host" {
  type        = string
  description = "Public host name, e.g. ci.example.com"
}

variable "trusted_proxies" {
  type        = number
  default     = 2 # edge Traefik + Traefik on the Nomad node
  description = "Reverse proxies in front of the server (see docs/configuration.md)"
}

variable "service_provider" {
  type        = string
  default     = "nomad" # "consul": e.g. for Fabio, which routes Consul services by urlprefix- tags
  description = "Catalog the service conduit is registered in: nomad or consul"
  validation {
    condition     = contains(["nomad", "consul"], var.service_provider)
    error_message = "The service_provider variable must be nomad or consul."
  }
}

variable "route_tags" {
  type        = list(string)
  default     = [] # e.g. ["urlprefix-ci.example.com/"] for Fabio
  description = "Extra service tags for a router other than Traefik; a canary gets them only once promoted"
}

variable "agent_work_dir" {
  type        = string
  default     = "" # empty: no agent sidecar
  description = "Agent sidecar: workspace path, the same inside the agent and on the host; empty = no sidecar"
}

variable "agent_mounts" {
  type        = string
  default     = "host_volume" # "bind": Docker bind mounts instead (client needs docker.volumes.enabled)
  description = "Agent sidecar: how the Docker socket and agent_work_dir get into it: host_volume or bind"
  validation {
    condition     = contains(["host_volume", "bind"], var.agent_mounts)
    error_message = "The agent_mounts variable must be host_volume or bind."
  }
}

variable "agent_parallel" {
  type    = number
  default = 2
}

variable "agent_steps_nomad" {
  type        = string
  default     = "" # e.g. "https://nomad.example:4646": step containers become Nomad jobs; "" = docker run
  description = "Agent sidecar: Nomad address for step jobs (token: key steps_token in nomad/jobs/conduit)"
}

variable "agent_steps_namespace" {
  type    = string
  default = "ci"
}

locals {
  sidecar     = var.agent_work_dir != ""
  agent_token = "/conduit/keys/agent.token" # created by the server on first start (agent_token_file)
}

job "conduit" {
  datacenters = ["*"]
  type        = "service"

  group "server" {
    count = 1 # exactly one: SQLite and the in-memory OIDC state are single-instance

    volume "conduit" {
      type      = "host"
      source    = "conduit"
      read_only = false
    }

    dynamic "volume" {
      for_each = local.sidecar && var.agent_mounts == "host_volume" ? { docker-sock = "docker-sock", work = "conduit-work" } : {}
      labels   = [volume.key]
      content {
        type      = "host"
        source    = volume.value
        read_only = false
      }
    }

    network {
      port "http" { to = 8000 }
    }

    # deregister the service first, then stop the old allocation: Traefik stops routing to it before it goes away
    shutdown_delay = "5s"

    service {
      provider = var.service_provider
      name     = "conduit"
      port     = "http"
      tags = concat([
        "traefik.enable=true",
        "traefik.http.routers.conduit.rule=Host(`${var.host}`)",
        # old links used the path prefix /CICD; send them to the root (always https: TLS ends before this Traefik)
        "traefik.http.routers.conduit.middlewares=conduit-legacy",
        "traefik.http.middlewares.conduit-legacy.redirectregex.regex=^https?://([^/]+)/CICD(/.*)?$",
        "traefik.http.middlewares.conduit-legacy.redirectregex.replacement=https://$${1}$${2}",
        "traefik.http.middlewares.conduit-legacy.redirectregex.permanent=true",
        # Traefik's Nomad provider ignores Nomad's check results, so Traefik checks each backend itself
        # and only sends traffic to allocations whose /api/health answers 200
        "traefik.http.services.conduit.loadbalancer.healthcheck.path=/api/health",
        "traefik.http.services.conduit.loadbalancer.healthcheck.interval=5s",
        "traefik.http.services.conduit.loadbalancer.healthcheck.timeout=3s",
      ], var.route_tags)
      # no traefik.enable: a canary gets traffic only once it is healthy and promoted
      canary_tags = ["canary"]

      check {
        type     = "http"
        path     = "/api/health"
        interval = "15s"
        timeout  = "3s"
      }
    }

    # canary: the new version runs next to the old one until healthy, then takes over; a canary that fails
    # /api/health (database, master key, UI) is stopped and the job reverts to the last good version
    update {
      max_parallel      = 1
      canary            = 1
      auto_promote      = true
      health_check      = "checks"
      min_healthy_time  = "5s"
      healthy_deadline  = "2m"
      progress_deadline = "3m" # failed rollout -> revert after 3 min, not the default 10
      auto_revert       = true
    }

    restart {
      attempts = 5
      interval = "10m"
      delay    = "15s"
      mode     = "delay"
    }

    task "server" {
      driver = "docker"
      user   = "99:100"

      volume_mount {
        volume      = "conduit"
        destination = "/conduit"
      }

      config {
        image           = "${var.image_registry}conduit-ci:${var.image_tag}"
        ports           = ["http"]
        force_pull      = false
        readonly_rootfs = true
        mount {
          type   = "tmpfs"
          target = "/tmp"
        }
      }

      # CONDUIT_* keys of the Nomad Variable nomad/jobs/conduit (optional, see the top of this file)
      template {
        destination = "secrets/settings.env"
        env         = true
        data        = <<-EOT
          {{- range nomadVarList "nomad/jobs/conduit" }}{{ if eq .Path "nomad/jobs/conduit" }}
          {{- with nomadVar .Path }}{{ range $k, $v := . }}{{ if regexMatch "^CONDUIT_[A-Z0-9_]+$" $k }}
          {{ $k }}={{ $v | toJSON }}
          {{- end }}{{ end }}{{ end }}{{ end }}{{ end }}
        EOT
      }

      env {
        CONDUIT_PUBLIC_URL       = "https://${var.host}"
        CONDUIT_DATA             = "/conduit/data"
        CONDUIT_MASTER_KEY_FILE  = "/conduit/keys/master.key"
        CONDUIT_TRUSTED_PROXIES  = "${var.trusted_proxies}"
        CONDUIT_AGENT_TOKEN_FILE = local.sidecar ? local.agent_token : "" # empty: no token created
      }

      resources {
        cpu    = 200
        memory = 256
      }
    }

    # Agent sidecar (see the top of this file): starts after the server, stops with it
    dynamic "task" {
      for_each = local.sidecar ? ["agent"] : []
      labels   = [task.value]
      content {
        driver       = "docker"
        kill_timeout = "30s" # finish the current run on a stop; at most the client's max_kill_timeout, below progress_deadline

        lifecycle {
          hook    = "poststart" # the server creates the agent token on start
          sidecar = true
        }

        volume_mount {
          volume      = "conduit"
          destination = "/conduit"
          read_only   = true # only for keys/agent.token (the agent is root on the host via the socket anyway)
        }

        dynamic "volume_mount" {
          for_each = var.agent_mounts == "host_volume" ? { docker-sock = "/var/run/docker.sock", work = var.agent_work_dir } : {}
          content {
            volume      = volume_mount.key
            destination = volume_mount.value
          }
        }

        config {
          image        = "${var.image_registry}conduit-ci:${var.image_tag}"
          network_mode = "host"
          volumes      = var.agent_mounts == "bind" ? ["/var/run/docker.sock:/var/run/docker.sock", "${var.agent_work_dir}:${var.agent_work_dir}"] : []
          args         = ["agent", "--server", "https://${var.host}", "--parallel", "${var.agent_parallel}", "--nomad"]
        }

        template {
          destination = "local/steps.token" # not secrets/: that tmpfs is invisible to Docker when Nomad runs in a container
          perms       = "0400"
          data        = <<-EOT
            {{- with nomadVar "nomad/jobs/conduit" }}{{ with .steps_token }}{{ . }}{{ end }}{{ end }}
          EOT
        }

        env {
          CONDUIT_TOKEN_FILE             = local.agent_token
          CONDUIT_STEPS_NOMAD            = var.agent_steps_nomad
          CONDUIT_STEPS_NOMAD_NAMESPACE  = var.agent_steps_namespace
          CONDUIT_STEPS_NOMAD_NODE       = "${node.unique.id}" # step jobs on this node: they share its Docker daemon
          CONDUIT_STEPS_NOMAD_TOKEN_FILE = "${NOMAD_TASK_DIR}/steps.token"
          TMPDIR                         = var.agent_work_dir
        }

        resources {
          cpu    = 500
          memory = 512
        }
      }
    }
  }
}
