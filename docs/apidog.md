# API tests with Apidog

`kit.apidog` runs the [Apidog CLI](https://www.npmjs.com/package/apidog-cli) (`apidog run`, npm package
`apidog-cli`, major version 2 by default) in a Node container. It shows a live panel in the run view (requests and
assertions so far, totals over every scenario of a suite or folder run and, with `upload_report`, a link to the
uploaded Apidog report), and the JUnit report becomes test widgets, the per-pipeline trend and flaky-test data. A
failed request or assertion fails the step, unless `check=False`.

```python
from conduit import Pipeline, kit

p = Pipeline("orders-service")

@p.step(image=kit.NODE_IMAGE)
def api_tests(ctx):
    kit.apidog(ctx, suite="1234567", environment="891011",
               base_url="http://app:8080",
               env_vars={"tenant": "demo"},
               secret_vars={"apiKey": "ORDERS_TEST_API_KEY"})
```

## 1. Authentication

The CLI logs in with an Apidog **access token**:

1. In the Apidog app, create an API access token in the account settings (at the time of writing: *Account settings → API Access Token*) for a user who can see the
   project. A service account is better than a personal one.
2. Store it in Conduit as a secret of type *Token* named **`APIDOG_ACCESS_TOKEN`** (*Secrets* page, or
   `server.py setsecret APIDOG_ACCESS_TOKEN`). For local runs, set `CONDUIT_SECRET_APIDOG_ACCESS_TOKEN`.
   If the secret has another name, pass `token_secret="NAME"`, e.g. one token per team.

The token reaches the CLI as an environment variable (`--access-token "$APIDOG_ACCESS_TOKEN"`). It never appears in
the command line or the log, and is masked if the CLI prints it.

A `collection` (see below) runs offline and needs no token.

## 2. What to run

Pass **exactly one** of these:

| Parameter | CLI | What it runs |
|---|---|---|
| `scenario="123"` | `-t` | One test scenario |
| `folder="456"` | `-f` | All test scenarios in a folder |
| `suite="789"` | `--test-suite` | A test suite |
| `case="321"` | `--test-case` | A single test case |
| `collection="apidog/smoke.apidog-cli.json"` | `run <file>` | A scenario exported to a file in the repository; no token, no Apidog cloud |

The IDs are in the Apidog app. The quickest way: the scenario or suite has a CI/CD tab with a ready-made Apidog CLI command. That command contains `-t …`/`--test-suite …`, `-e …` and, for newer projects, `--project …`.

With several projects or branches:

| Parameter | CLI | |
|---|---|---|
| `project="42"` | `--project` | Project ID, needed when the scenario is selected by name or a branch is given |
| `branch="sprint-7"` | `--branch` | Sprint branch of the project; default is the main branch |

Running the tests of the branch that was built: `branch=ctx.params.get("ref")`, if the Apidog branch has the same
name.

## 3. Target host and variables

Apidog requests take their host from the **environment**: either its base URL, or a variable such as
`{{baseUrl}}`.

| Parameter | CLI | Use |
|---|---|---|
| `environment="891011"` | `-e` | Apidog environment (ID) with base URL and variables, e.g. "Test" |
| `base_url="http://app:8080"` | `--env-var baseUrl=…` | The host of *this* run, e.g. the app started with `ctx.service` or the freshly deployed test environment |
| `base_url_var="baseUrl"` | | Name of that variable, if your project calls it `host`, `apiUrl` and so on |
| `env_vars={"k": "v"}` | `--env-var k=v` | Overrides environment variables |
| `global_vars={"k": "v"}` | `--global-var k=v` | Overrides global variables |
| `secret_vars={"apiKey": "SECRET"}` | `--env-var apiKey="$…"` | Environment variable taken from a Conduit **secret**; the value is only in the process environment and masked in the log |
| `variables="apidog/vars.json"` | `--variables` | Environment and global variables from a JSON file in the repository |

**Important:** the CLI has no option that replaces the base URL configured in an Apidog environment. `base_url`
only works if the requests or the environment's base URL use the variable, i.e. `{{baseUrl}}/orders`. In the
environment, set the base URL to `{{baseUrl}}` and give `baseUrl` a default value. The app then keeps working with
the default, and Conduit overrides it per run.

Pipeline parameters as variables:

```python
kit.apidog(ctx, suite="789", environment="891011",
           base_url=f"https://orders-{ctx.params['stage']}.example.com",
           env_vars={"releaseTag": ctx.params.get("revision", "")})
```

App and database inside the run, reachable by service name:

```python
@p.step(needs=[image], image=kit.NODE_IMAGE)
def api_tests(ctx):
    ctx.service("app", ctx.vars["image"], port=8080, wait_http="/actuator/health")
    kit.apidog(ctx, scenario="123", environment="891011", base_url="http://app:8080")
```

## 4. Run options

| Parameter | CLI | |
|---|---|---|
| `iterations=3` | `-n` | Repeat runs |
| `iteration_data="apidog/users.csv"` | `-d` | Data-driven run, CSV/JSON file or Apidog test data ID |
| `on_error="continue"` | `--on-error` | `ignore`, `continue` or `end` |
| `timeout=10000` | `--timeout-request` | Milliseconds per request |
| `insecure=True` | `-k` | Skip TLS verification. Avoid it; prefer `ca_cert`. |
| `ca_cert="certs/ca.pem"` | `--ssl-extra-ca-certs` | Extra trusted CA, e.g. a company CA. Use `ctx.secret_file(...)` for a CA from a secret. |
| `html=True` | `-r …,html` | Also an HTML report, kept as a run artifact (opens in a new tab from the run page, sandboxed: its scripts cannot reach Conduit) |
| `upload_report=True` / `"detail"` | `--upload-report [value]` | Result in the Apidog app as well; its URL becomes a link in the run view |
| `carry_runtime_variables=True` | `--carry-runtime-variables` | Variables a scenario sets reach the next scenario of a suite/folder run |
| `api_base_url="https://api.eu.apidog.com"` | `--api-base-url` | Apidog API of the account's region; EU accounts need it |
| `out="reports/apidog"` | `--out-dir` | Report directory |
| `check=False` | | Don't fail the step; read the result from the returned counts |
| `version="2.2.12"` | `apidog-cli@…` | Pin the CLI version (default `2`, the latest 2.x) |
| `extra="--delay-request 100"` | | Any other CLI option |
| `image=kit.NODE_IMAGE` | | Node image the CLI runs in |

It returns the JUnit totals: `{"tests", "failures", "errors", "skipped", "time"}`.

## 5. Without an Apidog account: FAKE mode

`fake=True`, or `fake="auto"` when the token secret is missing, replaces the CLI with simple HTTP checks from
`cases="apidog/cases.json"` against `base_url`:

```json
[{"name": "health", "path": "/actuator/health", "status": 200, "contains": "UP"},
 {"name": "create order", "method": "POST", "path": "/orders", "body": {"sku": "A1"}, "status": 201,
  "json": {"status": "NEW"}}]
```

The result is the same JUnit evaluation, marked with a warning badge. This is for demos and for pipelines that should
run before anyone has an Apidog account. It does not replace the real scenarios.

## Tested

- The command line for every option was checked.
- The real CLI (2.2.12) accepts all options and stops at authentication with a dummy token.
- The live panel was tested with recorded CLI output.
- A run against a real Apidog project needs your token and IDs.
