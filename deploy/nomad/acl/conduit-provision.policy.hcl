# Token for dispatching the on-demand agent job and counting its instances: the server's CONDUIT_ONDEMAND_NOMAD_TOKEN,
# or `python -m conduit provision --provider nomad`.
# nomad acl policy apply -description "Conduit agent provisioner" conduit-provision conduit-provision.policy.hcl
# nomad acl token create -name conduit-provision -policy conduit-provision
namespace "default" {
  capabilities = ["list-jobs", "read-job", "dispatch-job"]
}
