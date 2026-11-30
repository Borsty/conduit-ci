# Conduit server alone on Nomad, data in a Nomad host volume (no Docker bind mounts needed), reached through a
# Traefik with the Nomad provider. Agents run elsewhere (python -m conduit agent), or
# on demand: the server dispatches conduit-agent-ondemand.nomad.hcl with CONDUIT_ONDEMAND_NOMAD and
# CONDUIT_ONDEMAND_NOMAD_TOKEN in the settings variable below (docs/configuration.md, ondemand).
#
# Prerequisites:
#   * Nomad client config:   host_volume "conduit" { path = "/srv/conduit" }
#     with /srv/conduit/data (database) and /srv/conduit/keys/master.key (back both up!), owned by 99:100.
#   * Image conduit-ci:<image_tag> (Dockerfile in the repo root) on the client (or a registry via image_registry).
#   * A Traefik with the Nomad provider (exposedByDefault=false) in front, e.g. behind an edge Traefik.
#
# Instance settings (retention, OIDC, …) without changing this file: every CONDUIT_* key of the Nomad Variable
# nomad/jobs/conduit becomes an environment variable of the server, e.g.
#   nomad var put -force nomad/jobs/conduit CONDUIT_KEEP_RUNS=50 CONDUIT_KEEP_DAYS=90 CONDUIT_ARCHIVE=file:///conduit/archive
# Changing the variable restarts the server.
#
# Self-update: deploy/conduit.pipeline.py builds and rolls out this job from Git.
# Run:  nomad job run -var host=ci.example.com -var image_tag=… deploy/nomad/conduit-server.nomad.hcl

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

    network {
      port "http" { to = 8000 }
    }

    # deregister the service first, then stop the old allocation: Traefik stops routing to it before it goes away
    shutdown_delay = "5s"

    service {
      provider = "nomad"
      name     = "conduit"
      port     = "http"
      tags = [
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
      ]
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
        CONDUIT_PUBLIC_URL      = "https://${var.host}"
        CONDUIT_DATA            = "/conduit/data"
        CONDUIT_MASTER_KEY_FILE = "/conduit/keys/master.key"
        CONDUIT_TRUSTED_PROXIES = "${var.trusted_proxies}"
      }

      resources {
        cpu    = 200
        memory = 256
      }
    }
  }
}
