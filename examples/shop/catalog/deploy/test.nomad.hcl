# Shop catalog (test): 1 Instanz, fester Port 18081 auf 172.17.0.1. Ohne Consul: Gesundheit = Task läuft.
variable "image" { type = string }

job "shop-catalog-test" {
  datacenters = ["demo"]
  type        = "service"

  group "app" {
    count = 1
    network {
      port "http" {
        static = 18081
        to     = 8080
      }
    }

    update {
      max_parallel     = 1
      health_check     = "task_states"
      min_healthy_time = "5s"
      healthy_deadline = "2m"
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
        cpu    = 100
        memory = 64
      }
    }
  }
}
