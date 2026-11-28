# Beispiel-Nomad-Job; Werte (Datacenter, Ports, Ressourcen) an die eigene Umgebung anpassen.
variable "image" { type = string }

job "demo-service" {
  datacenters = ["dc1"]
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
      health_check     = "checks"
      auto_revert      = true
      min_healthy_time = "15s"
    }

    service {
      name = "demo-service"
      port = "http"
      check {
        type     = "http"
        path     = "/actuator/health"
        interval = "10s"
        timeout  = "2s"
      }
    }

    task "app" {
      driver = "docker"
      config {
        image = var.image
        ports = ["http"]
      }
      resources {
        cpu    = 500
        memory = 768
      }
    }
  }
}
