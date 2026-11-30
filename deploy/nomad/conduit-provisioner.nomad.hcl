# Agent provisioner as a Nomad job: polls the server's queue and dispatches conduit-agent-ondemand.nomad.hcl once per
# agent while runs wait (python -m conduit provision --provider nomad). It only talks HTTP to the Conduit and Nomad
# APIs: no Docker socket, no work dir, no mounts. It never stops an agent, so restarting or redeploying it is harmless.
#
# Prerequisites:
#   * conduit-agent-ondemand registered (nomad job run … conduit-agent-ondemand.nomad.hcl), same -var parallel.
#   * A Conduit API token without secret access (the queue needs no more):
#       nomad alloc exec -task server <server alloc> python server.py token provisioner -     (prints the token once)
#   * A Nomad token with acl/conduit-provision.policy.hcl (list-jobs, read-job, dispatch-job):
#       nomad acl policy apply -description "Conduit agent provisioner" conduit-provision acl/conduit-provision.policy.hcl
#       nomad acl token create -name conduit-provision -policy conduit-provision          (SecretID)
#   * Both in this job's Nomad Variable:
#       nomad var put nomad/jobs/conduit-provisioner conduit_token=<token> nomad_token=<SecretID>
#
# Run:  nomad job run -var image_tag=… -var server=https://ci.example.com deploy/nomad/conduit-provisioner.nomad.hcl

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
  description = "Conduit server URL (the agents get the same URL)"
}

variable "nomad_addr" {
  type        = string
  default     = "http://127.0.0.1:4646"   # the local Nomad client, host network
  description = "Nomad API as the provisioner reaches it"
}

variable "max" {
  type    = number
  default = 4
}

variable "parallel" {
  type    = number
  default = 1   # must match conduit-agent-ondemand's -var parallel
}

variable "interval" {
  type    = number
  default = 15
}

job "conduit-provisioner" {
  datacenters = ["*"]
  type        = "service"

  group "provisioner" {
    count = 1   # two would both dispatch for the same queued runs

    network {
      mode = "host"
    }

    restart {
      attempts = 10
      interval = "10m"
      delay    = "15s"
      mode     = "delay"
    }

    task "provisioner" {
      driver = "docker"

      config {
        image        = "${var.image_registry}conduit-ci:${var.image_tag}"
        network_mode = "host"
        args = ["provision", "--server", var.server, "--provider", "nomad", "--max", "${var.max}",
                "--interval", "${var.interval}", "--opt", "parallel=${var.parallel}"]
      }

      template {
        destination = "secrets/tokens.env"   # read by Nomad itself (env = true), so the tmpfs is fine here
        env         = true
        perms       = "0400"
        data        = <<-EOT
          {{- with nomadVar "nomad/jobs/conduit-provisioner" }}
          CONDUIT_TOKEN={{ .conduit_token }}
          NOMAD_TOKEN={{ .nomad_token }}
          {{- end }}
        EOT
      }

      env {
        NOMAD_ADDR = var.nomad_addr
      }

      resources {
        cpu    = 100
        memory = 128
      }
    }
  }
}
