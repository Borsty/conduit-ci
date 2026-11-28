# Conduit server alone on Nomad, data in a Nomad host volume (no Docker bind mounts needed), reached through a
# Traefik with the Nomad provider. Agents run elsewhere (python -m cicd agent / provision).
#
# Prerequisites:
#   * Nomad client config:   host_volume "conduit" { path = "/opt/conduit" }
#     with /opt/conduit/data (database) and /opt/conduit/keys/master.key (back both up!), owned by 99:100.
#   * Image conduit-server:<image_tag> on the client (or a registry via image_registry).
#   * A Traefik with the Nomad provider (exposedByDefault=false) in front, e.g. behind an edge Traefik.
#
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

    service {
      provider = "nomad"
      name     = "conduit"
      port     = "http"
      tags = [
        "traefik.enable=true",
        "traefik.http.routers.conduit.rule=Host(`${var.host}`)",
      ]

      check {
        type     = "http"
        path     = "/CICD/api/health"
        interval = "15s"
        timeout  = "3s"
      }
    }

    update {
      max_parallel     = 1
      health_check     = "checks"
      min_healthy_time = "5s"
      healthy_deadline = "2m"
      auto_revert      = true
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
        image           = "${var.image_registry}conduit-server:${var.image_tag}"
        ports           = ["http"]
        force_pull      = false
        readonly_rootfs = true
        mount {
          type   = "tmpfs"
          target = "/tmp"
        }
      }

      env {
        CICD_PUBLIC_URL      = "https://${var.host}"
        CICD_DATA            = "/conduit/data"
        CICD_MASTER_KEY_FILE = "/conduit/keys/master.key"
        CICD_TRUSTED_PROXIES = "${var.trusted_proxies}"
      }

      resources {
        cpu    = 200
        memory = 256
      }
    }
  }
}
