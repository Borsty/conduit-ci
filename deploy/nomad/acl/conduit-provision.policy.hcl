# Token for `python -m conduit provision --provider nomad`: dispatch the on-demand agent job and count its instances.
# nomad acl policy apply -description "Conduit agent provisioner" conduit-provision conduit-provision.policy.hcl
# nomad acl token create -name conduit-provision -policy conduit-provision
namespace "default" {
  capabilities = ["list-jobs", "read-job", "dispatch-job"]
}
