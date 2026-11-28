# Spring-Boot-Demo auf dem Demo-Nomad (Claude-Bridge). Ohne Consul: Gesundheit = Task läuft (task_states).
variable "image" { type = string }

job "demo-service" {
  datacenters = ["demo"]
  type        = "service"

  group "app" {
    count = 2
    network {
      port "http" {
        to = 8080
      }
    }

    update {
      max_parallel     = 1
      health_check     = "task_states"
      min_healthy_time = "20s"
      healthy_deadline = "3m"
      auto_revert      = true
    }

    task "app" {
      driver = "docker"
      config {
        image      = var.image
        ports      = ["http"]
        force_pull = false   # lokal gebautes Image, keine Registry
      }
      resources {
        cpu    = 300
        memory = 384
      }
    }
  }
}
