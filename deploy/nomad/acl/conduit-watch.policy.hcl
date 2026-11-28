# Read-only token for an agent that only reports live status (--nomad) and does not deploy.
# nomad acl policy apply -description "Conduit live status" conduit-watch conduit-watch.policy.hcl
namespace "*" {
  policy = "read"
}
