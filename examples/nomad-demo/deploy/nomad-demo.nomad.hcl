# Demo-Job für den Ein-Knoten-Nomad auf Claude-Bridge (siehe ../README im cicd-CLAUDE.md, Abschnitt Demo-Nomad).
variable "image" { type = string }

job "nomad-demo" {
  datacenters = ["demo"]
  type        = "service"

  update {
    max_parallel     = 1
    health_check     = "task_states"   # kein Consul im Demo: gesund = Task läuft min_healthy_time lang
    min_healthy_time = "5s"
    healthy_deadline = "2m"
    auto_revert      = true
  }

  group "web" {
    count = 2
    network {
      port "http" { to = 80 }
    }
    task "nginx" {
      driver = "docker"
      config {
        image      = var.image
        ports      = ["http"]
        force_pull = false   # lokal gebautes Image, keine Registry
      }
      resources {
        cpu    = 50
        memory = 32
      }
    }
  }
}
