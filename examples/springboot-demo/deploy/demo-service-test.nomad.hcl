# Testumgebung der Spring-Boot-Demo (Apidog testet dagegen): 1 Instanz, fester Port 18080 auf 172.17.0.1.
# Ohne Consul: Gesundheit = Task läuft (task_states).
variable "image" { type = string }

job "demo-service-test" {
  datacenters = ["demo"]
  type        = "service"

  group "app" {
    count = 1
    network {
      port "http" {
        static = 18080
        to     = 8080
      }
    }

    update {
      max_parallel     = 1
      health_check     = "task_states"
      min_healthy_time = "10s"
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
