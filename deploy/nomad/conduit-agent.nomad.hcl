# Conduit build agent as a Nomad job: Nomad keeps the agent running, the agent starts each step as a sibling
# container through the client's Docker socket. Separate from the server job on purpose: deploying the server
# (often done by a pipeline running on this very agent) must not restart the agent.
#
# Prerequisites:
#   * Nomad client host volumes (no Docker bind mounts needed):
#       host_volume "docker-sock"  { path = "/var/run/docker.sock" }              # root on the host!
#       host_volume "conduit-work" { path = "/srv/conduit-work" }                 # workspaces, see below
#     or, on clients without them but with docker.volumes.enabled, -var mounts=bind (Docker bind mounts of
#     /var/run/docker.sock and work_dir, the latter created by Docker on first use)
#   * Image conduit-ci:<image_tag> (Dockerfile in the repo root) on the client or in image_registry.
#   * Optional: step containers as Nomad jobs (-var steps_nomad=http://127.0.0.1:4646): Docker driver with
#     volumes { enabled = true }, namespace "ci" and a token with acl/conduit-steps.policy.hcl stored as key
#     steps_token next to token in nomad/jobs/conduit-agent.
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

variable "sdk_tree" {
  type        = string
  default     = ""
  description = "Git tree hash of sdk/ in the image; the self-deploy skips the agent rollout while it is unchanged"
}

variable "server" {
  type        = string
  description = "Conduit server URL as the agent reaches it"
}

variable "work_dir" {
  type        = string
  description = "Path of the conduit-work host volume on the client (mounted at the same path)"
}

variable "mounts" {
  type        = string
  default     = "host_volume"   # "bind": Docker bind mounts instead (client needs docker.volumes.enabled)
  description = "How the Docker socket and work_dir get into the agent: host_volume or bind"
  validation {
    condition     = contains(["host_volume", "bind"], var.mounts)
    error_message = "The mounts variable must be host_volume or bind."
  }
}

variable "parallel" {
  type    = number
  default = 2
}

variable "steps_nomad" {
  type        = string
  default     = ""                   # e.g. "http://127.0.0.1:4646": step containers become Nomad jobs; "" = docker run
  description = "Nomad address for step jobs (token: key steps_token in nomad/jobs/conduit-agent)"
}

variable "steps_namespace" {
  type    = string
  default = "ci"
}

variable "args" {
  type        = list(string)
  default     = ["--nomad"]          # report the state of Nomad clusters (Deployments page); [] to turn off
  description = "Extra agent arguments"
}

job "conduit-agent" {
  meta {
    sdk_tree = var.sdk_tree
  }

  datacenters = ["*"]
  type        = "service"

  group "agent" {
    count = 1

    dynamic "volume" {
      for_each = var.mounts == "host_volume" ? { docker-sock = "docker-sock", work = "conduit-work" } : {}
      labels   = [volume.key]
      content {
        type      = "host"
        source    = volume.value
        read_only = false
      }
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

      dynamic "volume_mount" {
        for_each = var.mounts == "host_volume" ? { docker-sock = "/var/run/docker.sock", work = var.work_dir } : {}
        content {
          volume      = volume_mount.key
          destination = volume_mount.value
        }
      }

      config {
        image        = "${var.image_registry}conduit-ci:${var.image_tag}"
        network_mode = "host"
        volumes      = var.mounts == "bind" ? ["/var/run/docker.sock:/var/run/docker.sock", "${var.work_dir}:${var.work_dir}"] : []
        args         = concat(["agent", "--server", var.server, "--parallel", "${var.parallel}"], var.args)
      }

      template {
        destination = "local/agent.token"   # not secrets/: that tmpfs is invisible to Docker when Nomad itself runs in a container
        perms       = "0400"
        data        = <<-EOT
          {{- with nomadVar "nomad/jobs/conduit-agent" }}{{ .token }}{{ end }}
        EOT
      }

      template {
        destination = "local/steps.token"
        perms       = "0400"
        data        = <<-EOT
          {{- with nomadVar "nomad/jobs/conduit-agent" }}{{ with .steps_token }}{{ . }}{{ end }}{{ end }}
        EOT
      }

      env {
        CONDUIT_STEPS_NOMAD            = var.steps_nomad
        CONDUIT_STEPS_NOMAD_NAMESPACE  = var.steps_namespace
        CONDUIT_STEPS_NOMAD_NODE       = "${node.unique.id}"   # step jobs on this node: they share its Docker daemon
        CONDUIT_STEPS_NOMAD_TOKEN_FILE = "${NOMAD_TASK_DIR}/steps.token"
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
