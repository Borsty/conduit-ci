# Build agents on demand: a parameterized batch job the server dispatches once per agent while runs wait
# (server setting ondemand.nomad_addr / CONDUIT_ONDEMAND_NOMAD, docs/configuration.md), or a provisioner outside it:
#   python -m conduit provision --provider nomad --max 4 --opt parallel=1
# Each instance runs `agent --idle`, ends itself after that long without work, and its batch job completes. Nothing
# is ever stopped from outside, so no build is killed when there is less to do. Run it next to (or instead of) the
# permanent conduit-agent job; keep --nomad (Deployments page) on the permanent one only.
#
# Prerequisites: as conduit-agent.nomad.hcl (host volumes docker-sock and conduit-work, the agent image), or, on
# clients without those host volumes but with docker.volumes.enabled, -var mounts=bind (Docker bind mounts of
# /var/run/docker.sock and work_dir, the latter created by Docker on first use). The agent
# token goes into this job's own variable (dispatched jobs read the variables of their parent job):
#   nomad var put nomad/jobs/conduit-agent-ondemand token=<token> [steps_token=<token>]
# The dispatcher's Nomad token (server or provisioner): acl/conduit-provision.policy.hcl (list-jobs, read-job,
# dispatch-job).
#
# Run:  nomad job run -var image_tag=… -var server=https://ci.example.com -var work_dir=/srv/conduit-work \
#         deploy/nomad/conduit-agent-ondemand.nomad.hcl

variable "image_registry" {
  type    = string
  default = ""
}

variable "image_tag" {
  type    = string
  default = "latest"
}

variable "server" {
  type = string
}

variable "work_dir" {
  type = string
}

variable "parallel" {
  type    = number
  default = 1   # must match the server's ondemand.parallel (or the provisioner's --opt parallel=)
}

variable "idle" {
  type    = number
  default = 300   # seconds without work before the agent ends
}

variable "mounts" {
  type        = string
  default     = "host_volume"   # "bind": Docker bind mounts instead (client needs docker.volumes.enabled)
  description = "How the Docker socket and work_dir get into the agent: host_volume or bind"
  validation {
    condition     = contains(["host_volume", "bind"], var.mounts)
    error_message = "mounts must be host_volume or bind."
  }
}

variable "steps_nomad" {
  type    = string
  default = ""
}

variable "steps_namespace" {
  type    = string
  default = "ci"
}

job "conduit-agent-ondemand" {
  datacenters = ["*"]
  type        = "batch"

  parameterized {}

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
      attempts = 0   # a crashed agent is not restarted: the server dispatches a new one if runs still wait
      mode     = "fail"
    }

    reschedule {
      attempts  = 0
      unlimited = false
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
        args         = ["agent", "--server", var.server, "--parallel", "${var.parallel}", "--idle", "${var.idle}"]
      }

      template {
        destination = "local/agent.token"
        perms       = "0400"
        data        = <<-EOT
          {{- with nomadVar "nomad/jobs/conduit-agent-ondemand" }}{{ .token }}{{ end }}
        EOT
      }

      template {
        destination = "local/steps.token"
        perms       = "0400"
        data        = <<-EOT
          {{- with nomadVar "nomad/jobs/conduit-agent-ondemand" }}{{ with .steps_token }}{{ . }}{{ end }}{{ end }}
        EOT
      }

      env {
        # several agents share the host name (host network): each needs its own name, or they would take each
        # other's live channel and remove each other's step jobs
        CONDUIT_AGENT_NAME             = "${attr.unique.hostname}-${NOMAD_SHORT_ALLOC_ID}"
        CONDUIT_STEPS_NOMAD            = var.steps_nomad
        CONDUIT_STEPS_NOMAD_NAMESPACE  = var.steps_namespace
        CONDUIT_STEPS_NOMAD_NODE       = "${node.unique.id}"   # step jobs on this node: they share its Docker daemon
        CONDUIT_STEPS_NOMAD_TOKEN_FILE = "${NOMAD_TASK_DIR}/steps.token"
        CONDUIT_TOKEN_FILE             = "${NOMAD_TASK_DIR}/agent.token"
        TMPDIR                         = var.work_dir
      }

      resources {
        cpu    = 500
        memory = 512
      }
    }
  }
}
