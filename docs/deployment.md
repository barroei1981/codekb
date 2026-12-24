# Deploying to AWS

The CDK app in `infra/cdk/` deploys CodeKB as a shared service with sign-in:
ECS Fargate behind an internal Application Load Balancer, fronted by CloudFront
and AWS WAF, with an Amazon Cognito user pool that can federate to your own OIDC
provider. It builds the container image from this repository.

![CodeKB architecture: CloudFront and WAF in front of an internal ALB and ECS Fargate, with Cognito sign-in, S3, S3 Vectors, a KMS key for Git tokens, and a Bedrock guardrail](images/codekb-deployment.svg)

## Cost

> [!IMPORTANT]
> The default `alpha` stage and every stage except `dev` run **10 Fargate tasks
> of 4 vCPU and 16 GB each**. `dev` runs one. Review this before deploying. To
> change the count, edit `containerCount` in `infra/cdk/src/config/env.ts`.

Bedrock usage is the main workload-dependent cost. The deployment also incurs
Fargate, load balancer, CloudFront, WAF, log, storage, KMS and Cognito charges.
Estimate your configuration with the
[AWS Pricing Calculator](https://calculator.aws/) and see [the FAQ](faq.md#how-much-does-codekb-cost-to-run)
for Bedrock cost drivers.

## Prerequisites

- Node.js 22 or later and npm, the AWS CLI, and a running Docker (or finch, with
  `export CDK_DOCKER=finch`). The image is built on your machine.
- Bedrock access in `CODEKB_BEDROCK_REGION` (default `us-east-1`) to the model you
  deploy with (default Claude Opus 4.6) and to Titan Text Embeddings V2.
- Credentials for the target account, for example `export AWS_PROFILE=<profile>`.
  Confirm the account and role with `aws sts get-caller-identity` before deploying.
- A one-time CDK bootstrap in your deploy region and in `us-east-1`, where the WAF
  and, by default, the guardrail live. If `CODEKB_BEDROCK_REGION` differs from
  both, bootstrap that region too.

  ```bash
  npx cdk bootstrap aws://<account-id>/<deploy-region>
  npx cdk bootstrap aws://<account-id>/us-east-1
  # Only when Bedrock uses a third region:
  npx cdk bootstrap aws://<account-id>/<bedrock-region>
  ```

- VPC Block Public Access off in the deploy region, or an exclusion for the
  service's subnets. Check with
  `aws ec2 describe-vpc-block-public-access-options --region <region>`. When it
  blocks ingress, the `…-edge` stack fails with "You can't update an endpoint
  group that has endpoints in a subnet with Block Public Access enabled",
  because the CloudFront VPC origin can't attach to the internal load balancer.
  After that first run, add an `allow-bidirectional` exclusion for each private
  subnet of the `…-service` stack's VPC, then run the script again.

  ```bash
  aws ec2 create-vpc-block-public-access-exclusion --region <region> \
    --subnet-id <private-subnet-id> --internet-gateway-exclusion-mode allow-bidirectional
  ```

## Deploy

From the repository root:

```bash
CODEKB_STAGE=prod CODEKB_REGION=us-east-1 ./scripts/deploy.sh
```

`CODEKB_REGION` is required. The script prints the resolved settings before it
creates anything and the app URL at the end. It deploys the stacks in phases,
then redeploys Auth and Service after CloudFront provides the real host name for
the Cognito callback URLs. `npm run deploy` in `infra/cdk/` runs the same script.

In a new account this creates the storage and a Cognito user pool. Create your
first user with the commands the script prints:

```bash
aws cognito-idp admin-create-user --user-pool-id <id> --username <email> \
  --user-attributes Name=email,Value=<email> Name=email_verified,Value=true --region <region>
aws cognito-idp admin-set-user-password --user-pool-id <id> --username <email> \
  --password '<password>' --permanent --region <region>
```

Verify the deployment before sharing it:

1. Open the app URL and sign in as the user you created.
2. Confirm `curl -i https://<host>/api/health` returns 200.
3. Confirm an anonymous `curl -i https://<host>/api/spaces` returns 401. Stop if
   it returns data.
4. Create a small public-repository space and confirm it reaches **Ready**.

To connect an MCP client, see [MCP](mcp.md). Use the app URL the script printed.

### Reuse existing storage or a user pool

Export these before running the script. CloudFormation imports the existing
buckets, vector index and user pool without taking ownership. The deployment does
create and own its web and MCP app clients inside a reused pool.

```bash
# Existing storage: all three, or none
export CODEKB_S3_BUCKET=my-kb-bucket
export CODEKB_S3_VECTORS_BUCKET=my-vectors-bucket
export CODEKB_S3_VECTORS_INDEX=my-index

# Existing Cognito pool: both, or neither
export CODEKB_COGNITO_USER_POOL_ID=us-east-1_abc123
export CODEKB_COGNITO_DOMAIN_URL=https://my-pool.auth.us-east-1.amazoncognito.com
```

With an existing pool, the deploy adds and owns its web and MCP app clients and
registers their callback URLs. It doesn't alter pool settings, users, federation,
or existing clients.

If you reuse an existing knowledge-base bucket, add lifecycle rules that expire noncurrent
versions after one day for the prefixes `audit/` and `chats/`, and remove expired delete
markers. Without them, deleted chats and expired audit entries stay readable as previous
versions for as long as the bucket keeps noncurrent versions. The reference deployment
creates these rules itself. `put-bucket-lifecycle-configuration` replaces the whole
configuration, so merge the two rules below into the rules the bucket already has
(`aws s3api get-bucket-lifecycle-configuration --bucket my-kb-bucket` shows them):

```bash
aws s3api put-bucket-lifecycle-configuration --bucket my-kb-bucket \
  --lifecycle-configuration '{
    "Rules": [
      {
        "ID": "audit-noncurrent-expiry",
        "Status": "Enabled",
        "Filter": {"Prefix": "audit/"},
        "NoncurrentVersionExpiration": {"NoncurrentDays": 1},
        "Expiration": {"ExpiredObjectDeleteMarker": true}
      },
      {
        "ID": "chats-noncurrent-expiry",
        "Status": "Enabled",
        "Filter": {"Prefix": "chats/"},
        "NoncurrentVersionExpiration": {"NoncurrentDays": 1},
        "Expiration": {"ExpiredObjectDeleteMarker": true}
      }
    ]
  }'
```

### Upgrade

Pull the latest source, compare the new settings with the environment variables
you use, and run the script again with the same deployment identity and stage.
Existing spaces normally remain usable because upgrades don't rewrite them. If an
older Git space fails to load, refresh it; recreate an older zip space from its
archive.

## Stacks

Stacks are named `<prefix>-<component>`. The prefix is `CODEKB_PROJECT`
lowercased with a leading `aws` removed, plus the stage, so the defaults give
`codekb-alpha`.

| Stack | Contents |
| --- | --- |
| `…-storage` | Knowledge-base bucket, S3 access-log bucket, and S3 Vectors index. Skipped when you reuse storage. Retained on delete |
| `…-auth-secret` | Secrets Manager secret for an OIDC client secret. Only with OIDC federation on a new pool. Retained on delete |
| `…-auth` | Web and MCP app clients; for a new deployment, also the Cognito user pool and hosted-UI domain. With a reused pool, imports the pool and creates only the clients |
| `…-guardrail` | Bedrock guardrail, in `CODEKB_BEDROCK_REGION` |
| `…-service` | ECS Fargate service, internal ALB, KMS key for Git tokens |
| `…-waf` | CloudFront WebACL, in `us-east-1`. Includes a limit of 1,000 requests per 5 minutes per IP address |
| `…-certificate` | ACM certificate, in `us-east-1`. Only with a custom domain |
| `…-edge` | CloudFront distribution |

Logs go to CloudWatch Logs in the deploy region: `/ecs/<prefix>/otel` for CodeKB
and `/ecs/<prefix>/service` for the container's output.

## Settings

The deploy does **not** read `.env`. It reads the key variables below from your
shell; the reuse and OIDC sections above list the variables for those paths.
An unset optional setting keeps its default; [Configuration](configuration.md)
describes each one. Only the variables listed here reach the service.
Stage-profile values in `infra/cdk/src/config/env.ts` supply the default model and
Bedrock region, allowed Git hosts (`github.com`), summarization concurrency, task
count, and old-object retention.

| Variable | Default | Meaning |
| --- | --- | --- |
| `CODEKB_REGION` | required | Region to deploy into |
| `CODEKB_STAGE` | `alpha` | Stage name. `dev` selects the `dev` profile; anything else uses `default` |
| `CODEKB_PROJECT` | `AwsCodeKb` | Stack name prefix |
| `CODEKB_BEDROCK_REGION` | `us-east-1` | Region for Bedrock calls and the guardrail. Must offer your model |
| `CODEKB_BEDROCK_MODEL_ID` | from the profile | Default model for every workload. Its prefix (`us.`, `eu.`, ...) must match `CODEKB_BEDROCK_REGION` |
| `CODEKB_LLM_*`, `CODEKB_<WORKLOAD>_*` | unset | Thinking, effort and per-workload models; see [Configuration](configuration.md#thinking-effort-and-per-workload-models) |
| `CODEKB_REQUIRE_AUTHORIZATION` | `true` | `false` lets every signed-in user open every space |
| `CODEKB_BEDROCK_GUARDRAIL_ENABLED` | `true` | `false` skips the guardrail and sends source to Bedrock unredacted. Not recommended |
| `CODEKB_LLM_GATEWAY_ENABLED`, `_BASE_URL`, `_API_KEY_ENV`, `_API_KEY_HEADER`, `_PROTOCOL` | unset | Send text generation through your own AI gateway on HTTPS 443; see [Configuration](configuration.md#ai-gateway). Embeddings stay on Bedrock, and CodeKB applies the guardrail itself |
| `CODEKB_LLM_GATEWAY_API_KEY_SECRET_ARN` | unset | Required with the gateway. The complete ARN of a Secrets Manager secret you created with the gateway key as its value. ECS injects it into the variable named by `CODEKB_LLM_GATEWAY_API_KEY_ENV`. The secret must use the default `aws/secretsmanager` key, or a key whose policy lets the task execution role decrypt it |
| `CODEKB_DOMAIN_NAME`, `CODEKB_HOSTED_ZONE_NAME` | unset | Custom domain. Both required. Creates the certificate and a Route 53 alias |
| `CODEKB_CALLBACK_DOMAIN` | the CloudFront host | Host the Cognito callback URLs use. Set it when users reach CodeKB on another host name |
| `CODEKB_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `CODEKB_LOG_PAYLOAD_MAX` | `4000` | Characters logged per payload at `DEBUG`. `0` uncaps payload dumps, which can include source code |
| `CODEKB_COGNITO_REGION`, `CODEKB_COGNITO_IDP_NAME` | unset | For a reused pool: its region, and a federated provider to send users to |
| `CODEKB_PROPOSALS_ENABLED` | `false` | Daily hyperspace proposals |
| `CODEKB_ADMIN_SUBJECTS`, `CODEKB_ADMIN_GROUPS` | unset | Who may read the audit log and purge saved chats |
| `CODEKB_LLM_ALLOWED_MODELS` | unset | Models a chat or a space may choose |
| `CODEKB_AGENT_CUSTOM_INSTRUCTIONS`, `CODEKB_AGENT_VOCABULARY` | unset | Agent Hopper instructions and glossary |
| `CODEKB_AUDIT_*`, `CODEKB_CHATS_*`, `CODEKB_RETENTION_RUN_AT_UTC` | unset | Audit log and saved chats: queries and retention |
| `CODEKB_ANALYSIS_*`, `CODEKB_REFRESH_RESUME_ENABLED`, `CODEKB_DOCUMENT_*`, `CODEKB_MAX_SYMLINKS` | unset | Analysis: path patterns, resume, documents, links |
| `CODEKB_INSIGHT_*`, `CODEKB_ESTIMATE_*` | unset | Impact reports and pre-analysis estimates |
| `CODEKB_LOCK_*`, `CODEKB_SWEEPER_INTERVAL_SECONDS`, `CODEKB_SCHEDULER_*`, `CODEKB_SHUTDOWN_DEADLINE_SECONDS` | unset | Run coordination and scheduled refreshes. ECS stops a container 30 seconds after `SIGTERM`, so keep the shutdown deadline at 25 or less |
| `CODEKB_WEBHOOK_*` | unset | Largest push delivery and secret caching |
| `CODEKB_OAUTH_RELAY_TTL_SECONDS`, `CODEKB_OAUTH_CIMD_*` | unset | MCP sign-in |
| `CODEKB_COGNITO_PREFIX` | `<prefix>-<account>` | Hosted-UI domain prefix for a new pool. Must be unique in the region |
| `CODEKB_ALLOW_LOCALHOST_REDIRECTS` | unset | `true` adds `http://localhost:5173` callbacks, for UI development. Never in production |

### OIDC federation

To federate a new pool to your identity provider, set `CODEKB_OIDC_CLIENT_ID`
and `CODEKB_OIDC_ISSUER`. Optional: `CODEKB_OIDC_PROVIDER_NAME` (default
`OidcIdP`), `CODEKB_OIDC_ATTRIBUTE_MAPPING` (JSON), and `CODEKB_OIDC_ONLY=true` to
allow only federated users.

The client secret is never an environment variable. On the first deploy the
script creates an empty secret, `<prefix>-oidc-client-secret`, and waits for you
to press Enter. Store your provider's secret in it first:

```bash
aws secretsmanager put-secret-value --secret-id <prefix>-oidc-client-secret \
  --region <region> --secret-string '<client-secret>'
```

Without a terminal the script stops instead; store the secret, then re-run with
`CODEKB_OIDC_SECRET_READY=true`.

## Other commands

From `infra/cdk/`: `npm run build`, `npm run lint`, `npm run format`, and the CDK
CLI (`npx cdk list`, `npx cdk diff <stack>`). Deploy with the script rather than
`npx cdk deploy`: it passes the Cognito values the Web UI is built with, and
without them the UI has no sign-in.

## Requirements for any deployment

The CDK app is the supported way to run a shared instance. If you change it, or
run the container on other infrastructure, keep everything below. Skipping any of
these items leaves a security gap, not just a broken deploy.

### Sign-in

1. A Cognito user pool with a hosted-UI domain. Federate other identity providers
   into it over OIDC or SAML.
2. Two app clients without a client secret, with the authorization code grant and
   the `openid`, `email` and `profile` scopes:

   | Client | Callback URLs | Sign-out URL |
   | --- | --- | --- |
   | Web | `https://<host>/auth/callback`, `https://<host>` | `https://<host>` |
   | MCP | `https://<host>/oauth2/callback` | `https://<host>` |

3. These settings on the container:

   ```bash
   CODEKB_REQUIRE_AUTHENTICATION=true
   CODEKB_COGNITO_USER_POOL_ID=<region>_<id>
   CODEKB_COGNITO_APP_CLIENT_IDS=<web-client-id>,<mcp-client-id>
   CODEKB_COGNITO_DOMAIN_URL=https://<prefix>.auth.<region>.amazoncognito.com
   CODEKB_COGNITO_MCP_CLIENT_ID=<mcp-client-id>
   CODEKB_PUBLIC_DOMAIN=<host>
   # CODEKB_COGNITO_REGION=<region>   if the pool is not in CODEKB_S3_REGION
   # CODEKB_COGNITO_IDP_NAME=<name>   to skip the provider picker
   ```

4. An image built with `VITE_AUTH_ENABLED=true`, `VITE_COGNITO_DOMAIN` and
   `VITE_COGNITO_CLIENT_ID=<web-client-id>`. Without them the UI has no sign-in.

If the pool ID or the client IDs are missing, protected `/api` routes and the
MCP endpoint return 503. Never turn sign-in off behind an authenticating proxy
instead: with sign-in off, CodeKB trusts whatever identity the caller sends.

By default CodeKB ignores identity headers set by a proxy. To let your proxy
authenticate users, set `CODEKB_AUTHN_MODE=proxy_jwt` and the
`CODEKB_AUTHN_PROXY_*` settings (see [Configuration](configuration.md)). The proxy
must put a signed JWT in the configured header, strip any copy of that header sent
by a client, and be the only route to port 8000. Requests without a valid token are
refused, and CodeKB does not start if `CODEKB_AUTHN_PROXY_JWKS_URL` (https),
`CODEKB_AUTHN_PROXY_ISSUER` or `CODEKB_AUTHN_PROXY_AUDIENCE` is missing, or if
`CODEKB_REQUIRE_AUTHENTICATION` is `false`. In this mode Cognito sign-in and the MCP
sign-in handshake are off, so MCP clients authenticate through the proxy. The CDK
deployment keeps this mode off.

### Network

- Terminate TLS at a proxy or load balancer and forward HTTP to port 8000. Make
  port 8000 reachable from that proxy only.
- Health check: `GET /api/health` returns 200.
- Agent Hopper streams answers as server-sent events. Don't buffer them, and allow
  responses that last several minutes.
- A non-streamed `POST /api/agent/chat` holds the connection open with no data
  until the agent finishes. The CDK sets the CloudFront origin response timeout
  to 120 seconds, the most the default quota allows, and the load balancer idle
  timeout to 150 seconds. A longer run returns 504, so use
  `/api/agent/chat/stream` for long questions, as the Web UI does.
- Rate-limit at the edge, as the WAF stack does.
- Let `POST /api/webhooks/{provider}/{space_id}` through without a sign-in. The provider signs the
  request with the space's webhook secret; see [Security → Webhooks](security.md#webhooks). The
  proxy must:
  - forward `Content-Type`, `User-Agent`, `X-Hub-Signature-256`, `X-Hub-Signature`,
    `X-Gitlab-Token`, `X-GitHub-Event`, `X-Gitlab-Event`, `X-Event-Key`, `X-GitHub-Delivery` and
    `X-Request-UUID` on that path only;
  - never forward a client-sent `X-User-Identity` on any path;
  - accept POST bodies up to `webhooks.max_body_bytes` (1 MiB by default), and keep any managed
    web-application-firewall body-size rule from blocking them (the AWS WAF Common rule set
    blocks bodies over 8 KB);
  - rate-limit the path.

  The CDK deployment's CloudFront has a `/api/webhooks/*` behavior with its own origin request
  policy that forwards exactly those headers, over HTTPS only and without caching. Its WAF applies
  the Common rule set to this path with `SizeRestrictions_BODY` set to count only, and blocks the
  oversize bodies that rule labels on every other path the rule set inspects (see
  `infra/cdk/src/stacks/waf-rules.ts`). Push payloads over 8 KB therefore reach CodeKB.
- Under a path prefix, set `CODEKB_ROOT_PATH=/codekb` and build with
  `VITE_BASE=/codekb/`, and include the prefix in the callback URLs.
- Outbound access: see [Security → Network access](security.md#network-access).
- Building the image needs HTTPS to github.com release downloads, for the COBOL grammar. Without
  that access, set the build argument `CODEKB_GRAMMAR_MANIFEST_URL` to a mirror, or
  `CODEKB_COBOL_GRAMMAR=disabled`; see
  [How the image is built](development.md#how-the-image-is-built). A running container downloads
  no grammar.

SSH clone URLs do not work in the CDK deployment, which allows outbound TCP 443
only; use HTTPS clone URLs, for Azure DevOps too.

### AWS access

Run the container under a role (ECS task role, EKS pod identity, EC2 instance
profile) with the permissions in `CodeKBAccessPolicy`; see
[what `setup_aws.sh` creates](local.md#what-setup_awssh-creates). Avoid long-lived
access keys. Give each task disk for its largest repository under `/tmp/codekb`;
the CDK sizes tasks at 4 vCPU, 16 GB and 50 GiB.

### Replicas

- Sticky sessions are not required. The MCP sign-in handshake is stored in the
  knowledge-base bucket for ten minutes, so any replica can complete it. The CDK load
  balancer cookie may stay as an optimisation.
- `CODEKB_PIPELINE_POOL_SIZE` limits background jobs per replica, not in total.
- A space can be refreshed on a schedule (`PUT /api/spaces/{id}/schedule`, daily or weekly at a
  UTC time, for spaces from a Git repository). Every replica checks the schedules, and the one
  that creates a slot's record starts that refresh, so a slot never starts twice. A slot is run
  within `CODEKB_SCHEDULER_CATCH_UP_SECONDS` of its time or not at all: a deployment scaled to
  zero replicas runs no schedules. Each scheduled refresh uses the Git credential of the user
  who set the schedule, counts against `CODEKB_PIPELINE_POOL_SIZE` and the Bedrock spend like any
  refresh, and is audited as `system:scheduler`.
- After one replica refreshes a space, another can serve its cached version for up
  to `CODEKB_SOURCE_CACHE_REFRESH_CHECK_TTL_HOURS` (4 hours by default).
- Analysis, refresh, overview generation and delete take a lock on the space, kept
  in the knowledge-base bucket, so they are serialized across replicas. A second
  operation on a busy space is refused with `409` (`space_busy`, naming the running
  operation) and `GET /api/spaces/{id}/status` shows the holder. A replica that stops
  mid-operation frees the space once its lock expires; see
  [Coordination](configuration.md#coordination). If the bucket cannot be reached the
  operation is refused with `503` and does not start.
- A refresh writes a checkpoint under `spaces/{id}/refresh-checkpoint.json` and
  `spaces/{id}/runs/{run_id}/` in the knowledge-base bucket while it runs: one object per
  completed phase and per summarization batch. It deletes them when the run ends. They
  hold repository metadata and component descriptions, no more than the space's own
  objects, and the user subject that the resumed run needs to rebuild the Git credential.
- A first analysis, from a Git repository or a zip upload, writes the same kind of checkpoint under
  `spaces/{id}/analysis-checkpoint.json` and `spaces/{id}/runs/{run_id}/summarize/` and deletes
  it when the run ends. It holds the requested branch, the run settings, the commit and the
  ETag of the stored source archive, the component ids of each summarization batch, and the
  user subject that the resumed run needs to rebuild the Git credential.
- A replica that receives `SIGTERM` records its running analyses and refreshes as failed
  with `failure_reason` `shutdown` before it exits, and releases their locks. A run that has
  written a checkpoint is marked `resume_pending` and its lock is handed over, expired, so
  that another replica can continue it. Give the container at least
  `CODEKB_SHUTDOWN_DEADLINE_SECONDS` plus 5 seconds between `SIGTERM` and `SIGKILL`; the
  default is 25 seconds. A replica that is killed without a signal is noticed by the
  others: they record its runs as failed with `failure_reason` `lease_expired` within the
  lock lease (two minutes) plus the sweeper interval (one minute, see
  [Coordination](configuration.md#coordination)). Every replica also sweeps once when it
  starts. A run that has a checkpoint is resumed by the replica that finds it, unless
  `CODEKB_REFRESH_RESUME_ENABLED` or `CODEKB_ANALYSIS_RESUME_ENABLED` is `false`. A stop
  requested while such a run waits for its resume ends it stopped. Runs from a version
  without locks are still marked failed on the first detailed status check after 12 hours
  without progress.

### Audit log

Changes to spaces write audit entries to the knowledge-base bucket under the `audit/`
prefix, one object per entry, created once and never replaced. The product has no
endpoint that updates or deletes an entry, and the only code that deletes one is the daily
retention job ([Audit log and saved chats](configuration.md#audit-log-and-saved-chats)).
The permissions of the application role on the bucket are unchanged. If an entry cannot be written before a
change, the change is refused with `503`.

Administrators named in `CODEKB_ADMIN_SUBJECTS` or `CODEKB_ADMIN_GROUPS` read the log with
`GET /api/audit`, newest first, filtered by space, user, action and time (the last seven days
unless `from` and `to` are given; at most `CODEKB_AUDIT_QUERY_MAX_DAYS` days), and paged with
`next_cursor`. Anyone else gets `403`. Each query writes an `audit.read` entry that records
its filters, and is refused with `503` if that entry cannot be written.

Administrators who hold `users:purge` (the same `CODEKB_ADMIN_SUBJECTS` and
`CODEKB_ADMIN_GROUPS`) delete every saved chat of a removed user with
`DELETE /api/admin/users/{subject}/chats`, where `{subject}` is the URL-encoded Cognito
user ID (`sub`). The answer is `{"deleted": n}`, and `0` when the user has no chats, so the
call can be repeated. The call writes a `chats.purge` entry before and after it; the entry
names the hashed owner key of the chats, not the user.

Versioning keeps the previous versions of deleted objects for the bucket's noncurrent
version retention (90 days by default), so an entry deleted outside the product stays
readable as a noncurrent version until then.

## Tear down

Run `cdk destroy` from `infra/cdk/` with the settings you deployed with.
`deploy.sh` sets some of them itself, so pass them explicitly:

```bash
cd infra/cdk
npm run build
AWS_REGION=<region> CODEKB_PROJECT=<project> CODEKB_STAGE=<stage> \
  CODEKB_ENABLE_AUTH=true CODEKB_CALLBACK_DOMAIN=<host> \
  npx cdk destroy --all
```

With a reused pool, replace `CODEKB_ENABLE_AUTH=true` with
`CODEKB_COGNITO_USER_POOL_ID` and `CODEKB_COGNITO_DOMAIN_URL`. Also set any
`CODEKB_BEDROCK_REGION`, storage-reuse or OIDC variables you deployed with.
Without the auth settings, `--all` skips the `…-auth` stack, so confirm that
`npx cdk list` shows every stack first.

`cdk destroy` leaves retained resources in place: the knowledge-base and access-log
buckets, vector resources, Git-credentials KMS key, OIDC secret (when used), and
a CodeKB-created user pool. With a reused pool, destroy removes only the app
clients this deployment added. To remove retained data and keys, follow
[Decommissioning](security.md#decommissioning); don't delete resources that CodeKB
only reused.
