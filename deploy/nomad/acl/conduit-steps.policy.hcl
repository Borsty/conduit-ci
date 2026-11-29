# Token for agents that start their step containers as Nomad jobs (CONDUIT_STEPS_NOMAD, namespace "ci").
# nomad namespace apply -description "Conduit build steps" ci
# nomad acl policy apply -description "Conduit step jobs" conduit-steps conduit-steps.policy.hcl
namespace "ci" {
  policy = "write"
  variables {
    path "nomad/jobs/*" {   # environment of services, one variable per job, removed with the job
      capabilities = ["write", "read", "destroy", "list"]
    }
  }
}
