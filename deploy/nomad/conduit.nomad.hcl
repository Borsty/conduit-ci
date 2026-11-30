# conduit on Nomad: server + build agent in one group (they share the keys directory and talk over localhost).
#
# Prerequisites (see docs/deployment.md#nomad):
#   * Nomad client with the Docker driver and bind mounts allowed:
#       plugin "docker" { config { volumes { enabled = true } } }
#   * Image conduit-ci (Dockerfile in the repo root, server and agent) in a registry the client can pull from (or built locally on the client).
#   * Host directories on the client (created by you, owned by root):
#       /srv/conduit/data   database           /srv/conduit/keys   master key + agent token (back this up!)
#       /var/lib/conduit-work  agent workspaces (same path inside and outside the container)
#   * Optional OIDC client secret as Nomad Variable:
#       nomad var put nomad/jobs/conduit oidc_client_secret=…
#
# Run:  nomad job run -var image_registry=registry.example.com/ deploy/nomad/conduit.nomad.hcl
# Then: nomad alloc exec -task server <alloc> sh -c 'python server.py adduser admin'   (password on stdin)

variable "image_registry" {
  type        = string
  default     = ""                       # e.g. "registry.example.com/" (trailing slash); empty = local images
  description = "Registry prefix for the conduit-ci image"
}

variable "image_tag" {
  type    = string
  default = "latest"
}

variable "public_url" {
  type    = string
  default = "https://ci.example.com"
}

variable "oidc_issuer" {
  type    = string
  default = ""                           # empty = password login only
}

job "conduit" {
  datacenters = ["*"]
  type        = "service"

  group "conduit" {
    count = 1                            # exactly one: SQLite and the in-memory OIDC state are single-instance

    network {
      port "http" {
        static = 8000
        to     = 8000
      }
    }

    service {
      name     = "conduit"
      port     = "http"
      provider = "nomad"
      tags     = ["traefik.enable=true", "traefik.http.routers.conduit.rule=Host(`ci.example.com`)"]

      check {
        type     = "http"
        path     = "/api/health"
        interval = "15s"
        timeout  = "3s"
      }
    }

    restart {
      attempts = 5
      interval = "10m"
      delay    = "15s"
      mode     = "delay"
    }

    task "server" {
      driver = "docker"

      config {
        image   = "${var.image_registry}conduit-ci:${var.image_tag}"
        ports   = ["http"]
        volumes = [
          "/srv/conduit/data:/data",
          "/srv/conduit/keys:/keys",
        ]
      }

      # Static configuration; environment variables below override single keys.
      template {
        destination = "local/conduit.yaml"
        data        = <<-YAML
          server:
            port: 8000
            base_path: ""
            public_url: ${var.public_url}
            data_dir: /data
          security:
            master_key_file: /keys/master.key
            create_master_key: true
            agent_token_file: /keys/agent.token
          oidc:
            issuer: "${var.oidc_issuer}"
            client_id: conduit
            client_secret_file: /secrets/oidc_client_secret
            allowed: [conduit-users]
            password_login: true
        YAML
      }

      # OIDC client secret from Nomad Variables (only rendered when the variable exists).
      template {
        destination = "secrets/oidc_client_secret"
        perms       = "0400"
        data        = <<-EOT
          {{- with nomadVar "nomad/jobs/conduit" }}{{ .oidc_client_secret }}{{ end }}
        EOT
      }

      env {
        CONDUIT_CONFIG = "${NOMAD_TASK_DIR}/conduit.yaml"
      }

      resources {
        cpu    = 200
        memory = 256
      }
    }

    task "agent" {
      driver = "docker"

      lifecycle {
        hook    = "poststart"                # start once the server runs (it creates the agent token)
        sidecar = true
      }

      config {
        image        = "${var.image_registry}conduit-ci:${var.image_tag}"
        network_mode = "host"                 # reach the server on 127.0.0.1:8000
        args         = ["agent", "--server", "http://127.0.0.1:8000", "--parallel", "2"]
        volumes = [
          "/var/run/docker.sock:/var/run/docker.sock",   # steps run as sibling containers: root on the host!
          "/var/lib/conduit-work:/var/lib/conduit-work",        # same path inside/outside, see docs/deployment.md
          "/srv/conduit/keys:/keys:ro",
        ]
      }

      env {
        CONDUIT_TOKEN_FILE = "/keys/agent.token"
        TMPDIR          = "/var/lib/conduit-work"
      }

      resources {
        cpu    = 500
        memory = 512
      }
    }
  }
}
