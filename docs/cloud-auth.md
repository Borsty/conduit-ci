# Cloud access via OIDC and Terraform pipelines

Conduit can act as an **OpenID Connect identity provider for pipeline steps** ("OIDC for CI", what Bitbucket
Pipelines and GitHub Actions call OIDC / workload identity federation). A step asks the server for a short-lived JWT
signed by Conduit, and the cloud trades that token for temporary credentials. For AWS this is
`AssumeRoleWithWebIdentity`. **No cloud keys are stored in Conduit.**

```python
from conduit import Pipeline, kit

p = Pipeline("infra-network")

@p.step(image=kit.TERRAFORM_IMAGE)
def infra(ctx):
    kit.terraform(ctx, dir="envs/prod",
                  auth={"provider": "aws", "role_arn": "arn:aws:iam::123456789012:role/conduit-tf-plan",
                        "region": "eu-central-1"},
                  apply_auth={"provider": "aws", "role_arn": "arn:aws:iam::123456789012:role/conduit-tf-apply",
                              "region": "eu-central-1", "environment": "prod"})
```

The step does the following:

1. Plans with a read-only role.
2. Shows the plan in the run view: the counts to create, update, replace and destroy, and the resources.
3. Waits for a human approval.
4. Only then gets a token whose `sub` ends in `:environment:prod`.
5. Applies the saved plan with the role that may write.

## How it works

| | |
|---|---|
| Issuer | `$CONDUIT_PUBLIC_URL$CONDUIT_BASE/api/idp`, e.g. `https://conduit.example.com/api/idp` |
| Discovery, keys | `<issuer>/.well-known/openid-configuration`, `<issuer>/jwks` (public, no login) |
| Token request | `POST /api/runs/<run>/id-token` with the agent's token: `{"step", "audience", "environment"?, "ttl"?}` (`ctx.id_token(...)` does this) |
| Algorithm | RS256, RSA-2048, `kid` in the header |
| Lifetime | 15 min by default, 60 s … 1 h (`ttl`). `kit.cloud_auth` re-fetches the token in the background into the same file, so long applies keep working. |

`CONDUIT_PUBLIC_URL` is required: without it the issuer is off and the IdP endpoints return 404. The cloud fetches
the discovery document and the keys from the internet, so these two paths must be reachable **without login** and
must not be blocked by a reverse proxy or an IP allowlist.

### Claims

```
sub           workspace:<ws>:pipeline:<pipeline>:ref:<branch>[:environment:<env>]
aud           what the step asked for (AWS: sts.amazonaws.com)
iss, iat, nbf, exp, jti
workspace, pipeline, ref, sha, run_id, run_number, step, triggered_by
environment, approved_by     only with an approved environment
```

AWS IAM can only match `sub` and `aud` of a custom provider, so everything that matters for access is in `sub`.

### Who gets a token

The server refuses (HTTP 403, audit entry `idtoken.denied`) unless all of these hold:

- the run is `running` and was **claimed by an agent**, and the request uses that agent's token. Local
  `conduit run --report` runs never get tokens, because they could report any branch name;
- the step is running (or waiting for its approval);
- the run has a branch, and the workspace, pipeline and branch names contain no `:`;
- with `environment`: it uses only letters, digits, `_` and `-` (at most 32), and a human **approved this step**
  (`ctx.approve`) first. `approved_by` names that person.

A token that was handed out is logged as `idtoken.issued` with its `sub`. The token value is masked in the logs and
written only to `.conduit-secrets/`, which is deleted at the end of the run.

## AWS setup

1. **IAM → Identity providers → Add provider → OpenID Connect.** Provider URL: the issuer, e.g.
   `https://conduit.example.com/api/idp`. Audience: `sts.amazonaws.com`. Recent AWS no longer needs a thumbprint
   for publicly trusted certificates. If the console asks for one, take it from the certificate chain of the host.
2. **Create a role per purpose** with a trust policy on that provider, for example a plan role for every branch of
   one pipeline:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": { "Federated": "arn:aws:iam::123456789012:oidc-provider/conduit.example.com/api/idp" },
    "Action": "sts:AssumeRoleWithWebIdentity",
    "Condition": {
      "StringEquals": { "conduit.example.com/api/idp:aud": "sts.amazonaws.com" },
      "StringLike":   { "conduit.example.com/api/idp:sub": "workspace:default:pipeline:infra-network:ref:*" }
    }
  }]
}
```

   The apply role only accepts main after an approval:

```json
"StringEquals": {
  "conduit.example.com/api/idp:aud": "sts.amazonaws.com",
  "conduit.example.com/api/idp:sub": "workspace:default:pipeline:infra-network:ref:main:environment:prod"
}
```

   Always pin `aud`, and pin `sub` at least to the workspace and pipeline. A bare `*` would let every pipeline on
   the server assume the role.
3. Give the plan role read access plus access to the state backend (S3 bucket, DynamoDB lock table). Give the apply
   role what the configuration manages.

`kit.cloud_auth(ctx, "aws", role_arn=..., region=..., environment=None, audience="sts.amazonaws.com", session_name=None, ttl=None, image=None)`
returns the environment for `ctx.sh`: `AWS_ROLE_ARN`, `AWS_WEB_IDENTITY_TOKEN_FILE`, `AWS_ROLE_SESSION_NAME`
(`conduit-<pipeline>-<run number>`, visible in CloudTrail), `AWS_STS_REGIONAL_ENDPOINTS` and the region. The AWS
CLI, the SDKs and the Terraform AWS provider pick these up by themselves:

```python
env = kit.cloud_auth(ctx, "aws", role_arn="arn:aws:iam::123456789012:role/deploy", region="eu-central-1",
                     image="amazon/aws-cli")
ctx.sh("aws sts get-caller-identity", env=env, image="amazon/aws-cli")
```

Pass the same `image` you run the command in, so that the token file path is right: `/workspace/...` in containers,
or the agent's path for host steps. `"aws-keys"` is the fallback with static keys from a *Username / password*
secret (`ACCESS_KEY_ID:SECRET_ACCESS_KEY`); prefer OIDC.

## `kit.terraform`

```python
kit.terraform(ctx, dir=".", auth=None, apply_auth=None, env=None, vars=None, var_files=(), backend_config=None,
              workspace=None, approve=True, plan_only=False, destroy=False, image=kit.TERRAFORM_IMAGE)
```

| | |
|---|---|
| `auth` / `apply_auth` | `{"provider": "aws", ...}` options of `cloud_auth`; `apply_auth` defaults to `auth` |
| `vars`, `var_files`, `backend_config` | `-var`, `-var-file`, `-backend-config` (e.g. `{"key": f"net/{ctx.params['stage']}.tfstate"}`) |
| `workspace` | `terraform workspace select -or-create` |
| `approve` | `True` asks before apply with the plan summary. A string sets the question. `False` applies without asking (then `environment` in `apply_auth` is refused). |
| `plan_only` | Plan and summary only, e.g. for pull request branches |
| `destroy` | `plan -destroy` |

It returns `{"changes": {"create", "update", "replace", "destroy", ...}, "applied", "outputs"}`. Sensitive outputs
are left out. Exit code 0 of `plan -detailed-exitcode` means "no changes": nothing is applied and nobody is asked.
The plan file is applied as it was approved and is deleted afterwards, because a plan can contain secrets in clear
text. It is never uploaded. The run view shows a live panel per `terraform plan`/`apply`, see
[Pipelines](pipelines.md#progress-panels-step-logs-and-eta).

Keep the Terraform state in a remote backend (S3 with a lock table, etc.): the workspace is gone after the run.

## Keys and rotation

The signing keys are created on first use. They are stored in the database encrypted with the master key, like
secrets. Rotate them with `python server.py idp-rotate`: the new key signs, and the previous one stays in the JWKS
so that tokens already handed out still verify (they live at most 1 h). `rotate-key` (master key) re-encrypts the
signing keys too.

## Other clouds

The providers are plain functions in `conduit/kit/cloud.py` (`PROVIDERS`). GCP (workload identity federation) and
Azure (federated credentials) work with the same token and only need an adapter that writes their credential
config. They are not built yet.

**Tested so far:** issuer, signing, JWKS verification and every refusal rule against a test server; the AWS adapter
(token file, refresh, masking) against that server; `kit.terraform` with real Terraform and the `local` provider. A
real `AssumeRoleWithWebIdentity` needs your AWS account and has not been run yet.
