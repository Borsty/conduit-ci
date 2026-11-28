# Demo job for a single-node Nomad.
variable "image" { type = string }

job "nomad-demo" {
  datacenters = ["demo"]
  type        = "service"

  update {
    max_parallel     = 1
    health_check     = "task_states"   # no Consul in the demo: healthy = task running for min_healthy_time
    min_healthy_time = "5s"
    healthy_deadline = "2m"
    auto_revert      = true
  }

  group "web" {
    count = 2
    network {
      port "http" { to = 80 }
    }
    # Nomad's own service discovery (no Consul): the Traefik on Claude-Bridge finds the allocations through it.
    service {
      provider = "nomad"
      name     = "nomad-demo"
      port     = "http"
      tags     = ["traefik.enable=true", "traefik.http.routers.nomad-demo.rule=Host(`nomad-demo.sjandt.de`)"]
      check {
        type     = "http"
        path     = "/"
        interval = "10s"
        timeout  = "2s"
      }
    }
    task "nginx" {
      driver = "docker"
      config {
        image      = var.image
        ports      = ["http"]
        force_pull = false   # locally built image, no registry
      }
      resources {
        cpu    = 50
        memory = 32
      }
    }
  }
}
