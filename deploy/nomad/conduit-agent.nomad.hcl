# Conduit build agent as a Nomad job: Nomad keeps the agent running, the agent starts each step as a sibling
# container through the client's Docker socket. Separate from the server job on purpose: deploying the server
# (often done by a pipeline running on this very agent) must not restart the agent.
#
# Prerequisites:
#   * Nomad client host volumes (no Docker bind mounts needed):
#       host_volume "docker-sock"  { path = "/var/run/docker.sock" }              # root on the host!
#       host_volume "conduit-work" { path = "/srv/conduit-work" }                 # workspaces, see below
#   * Image conduit-agent:<image_tag> (sdk/Dockerfile) on the client or in image_registry.
#   * Agent token in a Nomad Variable (only this job can read it):
#       nomad alloc exec -task server <server alloc> python server.py token nomad-agent   (prints the token once)
#       nomad var put nomad/jobs/conduit-agent token=<token>     (or -in=json from stdin, keeps it out of history)
#
# The workspace path must be the same inside the agent and on the host, because the step containers get
# "-v <workspace>:/workspace" from the agent but the host's Docker daemon resolves the path. Set var.work_dir
# to the host volume's path.
#
# Run:  nomad job run -var image_tag=… -var server=https://ci.example.com -var work_dir=/srv/conduit-work \
#         deploy/nomad/conduit-agent.nomad.hcl

variable "image_registry" {
  type    = string
  default = ""
}

variable "image_tag" {
  type    = string
  default = "latest"
}

variable "server" {
  type        = string
  description = "Conduit server URL as the agent reaches it"
}

variable "work_dir" {
  type        = string
  description = "Path of the conduit-work host volume on the client (mounted at the same path)"
}

variable "parallel" {
  type    = number
  default = 2
}

variable "args" {
  type        = list(string)
  default     = ["--nomad"]          # report the state of Nomad clusters (Deployments page); [] to turn off
  description = "Extra agent arguments"
}

job "conduit-agent" {
  datacenters = ["*"]
  type        = "service"

  group "agent" {
    count = 1

    volume "docker-sock" {
      type      = "host"
      source    = "docker-sock"
      read_only = false
    }

    volume "work" {
      type      = "host"
      source    = "conduit-work"
      read_only = false
    }

    network {
      mode = "host"
    }

    restart {
      attempts = 10
      interval = "10m"
      delay    = "15s"
      mode     = "delay"
    }

    update {
      max_parallel = 1
      auto_revert  = true
    }

    task "agent" {
      driver       = "docker"
      kill_timeout = "30s"

      volume_mount {
        volume      = "docker-sock"
        destination = "/var/run/docker.sock"
      }

      volume_mount {
        volume      = "work"
        destination = var.work_dir
      }

      config {
        image        = "${var.image_registry}conduit-agent:${var.image_tag}"
        network_mode = "host"
        args         = concat(["--server", var.server, "--parallel", "${var.parallel}"], var.args)
      }

      template {
        destination = "local/agent.token"   # not secrets/: that tmpfs is invisible to Docker when Nomad itself runs in a container
        perms       = "0400"
        data        = <<-EOT
          {{- with nomadVar "nomad/jobs/conduit-agent" }}{{ .token }}{{ end }}
        EOT
      }

      env {
        CONDUIT_TOKEN_FILE = "${NOMAD_TASK_DIR}/agent.token"
        TMPDIR             = var.work_dir
      }

      resources {
        cpu    = 500
        memory = 512
      }
    }
  }
}
