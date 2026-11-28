# Test environment of the Spring Boot demo (Apidog tests against it): 1 instance, fixed port 18080 on 172.17.0.1.
# Without Consul: healthy = task running (task_states).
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
        force_pull = false   # locally built image, no registry
      }
      resources {
        cpu    = 300
        memory = 384
      }
    }
  }
}
