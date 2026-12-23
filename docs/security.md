# Security

CodeKB runs in your AWS account. This page describes what it protects, what it
leaves to you, and how to remove its data.

- [Sign-in](#sign-in)
- [Space authorization](#space-authorization)
- [Git credential storage](#git-credential-storage)
- [Secrets in analyzed code](#secrets-in-analyzed-code)
- [Network access](#network-access)
- [Webhooks](#webhooks)
- [Decommissioning](#decommissioning)

## Sign-in

`CODEKB_REQUIRE_AUTHENTICATION` is `true` by default. It protects application API
routes and the MCP endpoint with tokens signed by your Amazon Cognito user pool.
If the pool isn't configured, protected routes return 503 rather than becoming
public. `/api/health`, OAuth discovery and callback endpoints, the push webhook
receiver under `/api/webhooks/` (see [Webhooks](#webhooks)), static UI assets,
SPA routes, and `OPTIONS` requests remain public by design. The
[CDK deployment](deployment.md) sets this up; [Requirements for any
deployment](deployment.md#sign-in) lists what it configures.
(`CODEKB_REQUIRE_AUTH` is an older name for the same setting.)

While an MCP client signs in, CodeKB keeps the client's callback address in the
knowledge-base bucket under `oauth-relay/`, for ten minutes
(`CODEKB_OAUTH_RELAY_TTL_SECONDS`), so any replica can finish the sign-in. The
object name is a SHA-256 hash of the OAuth `state` value, which is never stored
or logged; the first callback removes the record, and a sweep on every replica
removes the ones nobody used. A second sign-in with a `state` value already in
use is refused.

An MCP client may present an HTTPS URL as its client id
(`CODEKB_OAUTH_CIMD_ENABLED`). CodeKB then fetches the document at that URL once,
without following redirects, within 5 seconds and 64 KB by default, connecting to the address
it checked and verifying the certificate for the host name. The document must name
the same URL, list the requested redirect URI and describe a public client. It
grants nothing more: the redirect URI must still be a loopback address. Refusals
are returned to the client as `invalid_client` and never redirected. Dynamic
client registration and the registered client id work as before.

With `CODEKB_AUTHN_MODE=proxy_jwt`, CodeKB takes identity only from a JWT that your
own proxy puts in `CODEKB_AUTHN_PROXY_HEADER`. The token must be signed with a key
from `CODEKB_AUTHN_PROXY_JWKS_URL` using an allowed asymmetric algorithm, name
`CODEKB_AUTHN_PROXY_ISSUER` and `CODEKB_AUTHN_PROXY_AUDIENCE`, and not be expired.
A request without a valid token is refused with 401; bearer tokens and
`X-User-Identity` are not read. Per-space and per-hyperspace permissions apply to
that identity as for any other. This is only as strong as the network: the proxy
must remove any copy of the header a client sends and be the only route to port
8000, because CodeKB cannot check either. The mode is off by default, the header is
ignored while it is off, and startup fails without its settings. Rejections are
logged with a reason (`proxy_identity.rejected reason=...`), never the token.

With `CODEKB_REQUIRE_AUTHENTICATION=false`, requests are accepted without
verification. CodeKB takes identity from an unsigned bearer token, an unverified
`X-User-Identity` header, or a shared `local-dev` identity when neither is present.
Anyone who can reach the port can therefore choose another identity and act as
that user. Use this mode only for a [local setup](local.md) published on
`127.0.0.1`.

CodeKB doesn't terminate TLS or provide a general request-rate limiter. The
pipeline pool limits concurrent background jobs, but not searches, chat, UI or
MCP requests. Put CodeKB behind a proxy or load balancer that handles TLS and
request limits; the CDK deployment uses CloudFront and AWS WAF.

## Space authorization

`CODEKB_REQUIRE_AUTHORIZATION` is `true` by default. A signed-in user then sees
only the spaces they are allowed to, and searches, chat and MCP results are
limited the same way:

| Space source | Who can read it |
| --- | --- |
| Public repository | Every signed-in user |
| Private repository | Users whose saved Git token can read the repository. Refresh, delete and overview regeneration need maintainer or admin permission |
| Zip upload | Only the user who uploaded it |

Permissions are checked with the Git provider and cached for 4 hours
(`CODEKB_AUTHZ_REPO_CACHE_TTL_HOURS`), so a revoked grant can keep working that
long. Private repositories need a provider in `CODEKB_GIT_CREDENTIALS_PROVIDERS`
and the KMS key in `CODEKB_GIT_CREDENTIALS_KMS_KEY_ARN`; without them, only public
and zip spaces are reachable.

Set `CODEKB_REQUIRE_AUTHORIZATION=false` to let every signed-in user open every
space. With sign-in off, authorization uses an unverified, caller-controlled
identity and does not provide a security boundary.

## Git credential storage

A saved personal access token is stored in your knowledge-base bucket at
`users/<user-id>/gitcreds.json`. It is encrypted with a fresh AES-256-GCM data key
for every write, and that data key is encrypted by the KMS key in
`CODEKB_GIT_CREDENTIALS_KMS_KEY_ARN`. The user ID is part of the KMS encryption
context, so a token can't be decrypted under another user's identity.

Plan around two consequences:

- **CodeKB's AWS role can decrypt every saved token.** Treat control of the role
  or compromise of the application as access to all saved tokens. Ordinary users
  can manage only their own credentials, and the API never returns token values.
  Every `kms:Decrypt` call appears in CloudTrail.
- **Tokens share the knowledge-base bucket**, separated by key prefix and
  protected by Block Public Access, a TLS-only policy and the KMS encryption. A
  separate bucket isn't configurable.

Recommend read-only tokens scoped to the repositories users need.

`CODEKB_ALLOW_CREDENTIALS_IN_GIT_URL=true` accepts URLs such as
`https://user:token@host/repo.git` for deployments without the KMS key. The token
is then stored in the space's recorded URL, without the protection above.

## Secrets in analyzed code

When enabled, the supplied Amazon Bedrock guardrail attempts to anonymize the PII
categories and credential patterns configured by the CDK or setup script before
text-generation inference. Detection isn't exhaustive. Don't commit secrets or
use the guardrail as a substitute for secret scanning. Source archives in S3
remain unredacted.

The IAM policy denies text-generation calls that don't carry the guardrail, and
CodeKB won't start if the guardrail is enabled but
`CODEKB_BEDROCK_GUARDRAIL_ID` is unset. This enforces use of the guardrail; it
doesn't guarantee that every sensitive value is detected. Generated descriptions,
not raw source, are embedded in the vector index.

`CODEKB_BEDROCK_GUARDRAIL_ENABLED=false` turns the guardrail off in CodeKB and the
setup tools. Not recommended: source sent for generation is then unredacted.

With an [AI gateway](configuration.md#ai-gateway) the IAM policy cannot enforce the
guardrail, because the gateway calls Bedrock with its own credentials. CodeKB calls
`ApplyGuardrail` itself on every generation request and response instead, refuses
the call when the guardrail blocks, and refuses to start when the guardrail is on and
a workload's model path would skip it. The gateway receives the masked text only. It is
still an operator-run service that sees prompts and answers: secure and log it
accordingly. Embeddings do not go through the gateway.

## Network access

CodeKB has no vendor telemetry or phone-home service. It makes outbound HTTPS
calls to:

- AWS: S3, S3 Vectors, Bedrock, KMS, Cognito, and CloudWatch Logs if you export
  logs there. A cross-region inference profile (for example `us.`) can serve a
  request from another region in the same geography.
- Your AI gateway, if you set `CODEKB_LLM_GATEWAY_BASE_URL`, on HTTPS port 443 for
  text generation. Embeddings and `ApplyGuardrail` still go to Bedrock.
- The Git hosts in `CODEKB_ALLOWED_GIT_HOSTS`, to clone.
- The Git provider's API (`api.github.com`, `gitlab.com`, `api.bitbucket.org`, or
  your `CODEKB_*_CUSTOM_HOST`), to check repository visibility and permissions and
  to validate saved tokens.
- For Azure DevOps, `dev.azure.com` and `*.visualstudio.com` (clone and REST) and
  `app.vssps.visualstudio.com` (token validation and organisation listing), all on
  HTTPS port 443.
- An OTLP endpoint, if you configure one.
- The HTTPS URL an MCP client presents as its client id, to read its Client ID Metadata
  Document. The host must resolve to public addresses only; private, loopback,
  link-local and metadata addresses are always refused, whatever the Git settings.

A hostname that resolves to a private or loopback address needs
`CODEKB_ALLOW_PRIVATE_GIT_ADDRESSES=true`. An exact private IP literal explicitly
listed in `CODEKB_ALLOWED_GIT_HOSTS` is also allowed. Link-local, metadata,
multicast, reserved and unspecified addresses are always refused.

The app sets `X-Content-Type-Options` and `X-Frame-Options` on responses, and a
`Content-Security-Policy` on HTML responses (`CODEKB_SECURITY_HEADERS_ENABLED`).
HSTS is off until you set `CODEKB_SECURITY_HSTS`.

## Webhooks

`POST /api/webhooks/{provider}/{space_id}` takes the push webhook of GitHub, GitLab or Bitbucket.
It has no token. The Git provider proves itself with the secret of that one space: an HMAC-SHA256
signature of the body for GitHub (`X-Hub-Signature-256`) and Bitbucket (`X-Hub-Signature`), the
token itself for GitLab (`X-Gitlab-Token`). CodeKB compares in constant time and verifies the
signature on the raw body before it reads the JSON.

- The secret is created by `PUT /api/spaces/{id}/webhook` (change rights), shown once, and kept in
  the space's status sealed with the KMS key in `CODEKB_GIT_CREDENTIALS_KMS_KEY_ARN`, bound to the
  space and provider. Putting again replaces it, and the old secret stops working at once.
  A replica keeps an opened secret in memory for `CODEKB_WEBHOOK_SECRET_CACHE_SECONDS`.
- A delivery for an unknown space, a space without a webhook, or another provider than the
  space's is answered 401, the same as a wrong signature, so the route does not say which spaces
  exist. A wrong signature on a space with a webhook is logged and written to the audit log
  (`space.webhook.refresh`, outcome `denied`, actor `webhook:<provider>`); nothing starts.
- A push to the branch the space tracks starts a refresh. When the space is busy, one follow-up
  refresh runs when it is free, however many pushes arrive. Other branches, tags, branch
  deletions and other events are acknowledged with 202 and ignored.
- A body over `CODEKB_WEBHOOK_MAX_BODY_BYTES` (1 MB) is refused with 413 before anything is read.
  The secret, the signature and the payload are never logged.
- The route has no rate limit of its own; rate-limit it at the edge. Your proxy must pass the
  provider's headers on `/api/webhooks/` (see [Deploying to AWS → Network](deployment.md#network)).
- Set the webhook's content type to `application/json`. A repository with several spaces needs one
  webhook per space.

## Decommissioning

Deleting the CDK stacks or container doesn't delete retained data. Before any
manual deletion, confirm which resources CodeKB created and which it reused.
Never delete a reused resource just because CodeKB referenced it.

For a complete removal:

1. Stop CodeKB so it can't write new data.
2. Delete every version and delete marker from the versioned knowledge-base
   bucket, then delete the bucket. `aws s3 rm --recursive` removes only the
   current view and is not enough.
3. Delete the S3 Vectors index, then its vector bucket.
4. Empty every version from the retained S3 access-log bucket, then delete it.
5. If CodeKB created them and nothing else uses them, delete the retained Cognito
   user pool and OIDC client-secret.
6. Only after all encrypted Git-token objects and their versions are gone,
   schedule deletion of the Git-credentials KMS key (minimum 7 days).
7. For a CDK deployment, delete the container images each deploy pushed to the
   CDK bootstrap repository, `cdk-<qualifier>-container-assets-<account>-<region>`.

These actions are irreversible. Use the AWS console or your organization's
resource-removal workflow so you can inspect each retained resource, account and
region before confirming it.
