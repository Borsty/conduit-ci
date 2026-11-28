# Token for pipelines that deploy (kit.nomad_deploy, secret NOMAD_TOKEN). Also enough for the --nomad watcher.
# nomad acl policy apply -description "Conduit deploys" conduit-deploy conduit-deploy.policy.hcl
namespace "*" {
  policy = "write"
}

# jobs that mount host volumes (e.g. conduit-server.nomad.hcl) are refused with 403 without this
host_volume "*" {
  policy = "write"
}
