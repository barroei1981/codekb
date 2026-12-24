# Configuration

CodeKB reads its settings from environment variables. Built-in defaults live in
`backend/src/core/default.yaml`, and `.env.example` lists every variable you would
normally set, with a comment on each. This page covers the settings that need a
decision. The [CDK deployment](deployment.md#settings) takes its settings from
your shell instead.

`docker run --env-file` passes values exactly as written, so don't quote them.

- [Required settings](#required-settings)
- [Settings to decide on](#settings-to-decide-on)
- [Models](#models)
- [Thinking, effort and per-workload models](#thinking-effort-and-per-workload-models)
- [Agent Hopper instructions and vocabulary](#agent-hopper-instructions-and-vocabulary)
- [Coordination](#coordination)
- [Webhooks](#webhooks)
- [Estimates](#estimates)
- [Logs](#logs)

## Required settings

Set these before running `setup_aws.sh`. You choose the names; the script creates
the resources.

| Variable | Value |
| --- | --- |
| `CODEKB_AWS_ACCOUNT_ID` | Your account ID. Used by `setup_aws.sh` |
| `CODEKB_S3_BUCKET`, `CODEKB_S3_REGION` | Knowledge-base bucket and its region |
| `CODEKB_S3_VECTORS_BUCKET`, `CODEKB_S3_VECTORS_INDEX`, `CODEKB_S3_VECTORS_REGION` | Vector bucket, index and region |
| `CODEKB_BEDROCK_MODEL_ID`, `CODEKB_BEDROCK_REGION` | Default model and the region to call Bedrock in. See [Models](#models) |
| `CODEKB_ALLOWED_GIT_HOSTS` | Hosts CodeKB may clone from, e.g. `github.com`. Empty disables Git URLs. Config key `git.allowed_hosts` |
| `OTEL_LOGS_EXPORTER` | `none` or `otlp`. See [Logs](#logs) |

Set these from the output of `setup_aws.sh`:

| Variable | Value |
| --- | --- |
| `CODEKB_BEDROCK_GUARDRAIL_ID` | Guardrail ARN. CodeKB won't start without it while the guardrail is on |
| `CODEKB_GIT_CREDENTIALS_KMS_KEY_ARN` | KMS key ARN. Needed to encrypt saved tokens for private repositories |

For sign-in settings, see [Deploying to AWS → Sign-in](deployment.md#sign-in).

## Settings to decide on

| Variable | Default | Change it when |
| --- | --- | --- |
| `CODEKB_REQUIRE_AUTHENTICATION` | `true` | Only `false` for a [local setup](local.md). See [Security](security.md#sign-in) |
| `CODEKB_AUTHN_MODE` | `cognito` | Your own proxy authenticates users: set `proxy_jwt`. CodeKB then takes identity only from a signed JWT in `CODEKB_AUTHN_PROXY_HEADER`, verified against the key set, issuer and audience below. The header is ignored in `cognito` mode. Startup fails without the three required settings or with `CODEKB_REQUIRE_AUTHENTICATION=false`. See [Deploying to AWS → Sign-in](deployment.md#sign-in) and [Security](security.md#sign-in) |
| `CODEKB_AUTHN_PROXY_JWKS_URL` | unset | Required with `proxy_jwt`. An `https` URL of the proxy's signing keys (JWKS) |
| `CODEKB_AUTHN_PROXY_ISSUER`, `CODEKB_AUTHN_PROXY_AUDIENCE` | unset | Required with `proxy_jwt`. The `iss` and `aud` a token must carry |
| `CODEKB_AUTHN_PROXY_HEADER` | `X-CodeKB-Identity` | Your proxy uses another header name. It cannot be `X-User-Identity` |
| `CODEKB_AUTHN_PROXY_SUBJECT_CLAIM`, `CODEKB_AUTHN_PROXY_EMAIL_CLAIM`, `CODEKB_AUTHN_PROXY_GROUPS_CLAIM` | `sub`, `email`, `groups` | Your proxy names the claims differently. The user id claim is required; the email falls back to it; groups is a list of names or absent |
| `CODEKB_AUTHN_PROXY_ALGORITHMS` | `RS256,ES256` | Narrow or widen the accepted signature algorithms. Comma-separated, replaces the default; only RS*, PS* and ES* are allowed |
| `CODEKB_REQUIRE_AUTHORIZATION` | `true` | `false` lets every signed-in user open every space. See [Security](security.md#space-authorization) |
| `CODEKB_ADMIN_SUBJECTS`, `CODEKB_ADMIN_GROUPS` | unset | You want named people to read the audit log and purge saved chats. Comma-separated Cognito user IDs (`sub`) and Cognito group names; `GET /api/config` lists the permissions the caller holds in `permissions`. Empty means nobody can read the audit log or purge saved chats (fail closed) |
| `CODEKB_AUDIT_QUERY_MAX_DAYS` | `31` | You want `GET /api/audit` to accept a longer or shorter time range. It is also the most days one request scans before it returns a partial page with a `next_cursor` |
| `CODEKB_CHATS_ENABLED` | `true` | You do not want the text users type into Agent Hopper stored. `false` saves nothing, lists no chats and answers `404` on the chat endpoints. Chats are saved per user in the knowledge-base bucket under `chats/` and only their owner can read them |
| `CODEKB_CHATS_MAX_BYTES` | `1048576` | Saved chats should be larger or smaller. A chat over the limit loses its oldest question and answer pairs when it is saved and is marked truncated |
| `CODEKB_AUDIT_RETENTION_DAYS` | `365` | Audit entries should be kept for a shorter or longer time. Whole days older than this many days are deleted by the daily retention job and by nothing else. Must be at least `1`; startup fails otherwise. See [Audit log and saved chats](#audit-log-and-saved-chats) |
| `CODEKB_CHATS_RETENTION_DAYS` | `90` | Saved chats should be kept for a shorter or longer time. A chat not updated for this many days is deleted by the daily retention job. Must be at least `1`; startup fails otherwise. See [Audit log and saved chats](#audit-log-and-saved-chats) |
| `CODEKB_RETENTION_RUN_AT_UTC` | `03:00` | The retention job should run at another time of day. `HH:MM` in UTC; the job runs at the first check after this time, on one replica per day |
| `CODEKB_OAUTH_RELAY_TTL_SECONDS` | `600` | A person needs more than ten minutes to sign in to an MCP client. The pending sign-in is kept in the knowledge-base bucket under `oauth-relay/` for this long. See [Security](security.md#sign-in) |
| `CODEKB_OAUTH_CIMD_ENABLED` | `true` | You do not want MCP clients to identify themselves with a Client ID Metadata Document URL. `false` refuses every URL `client_id` with `invalid_client` and removes `client_id_metadata_document_supported` from the server metadata. Dynamic client registration is not affected. See [Security](security.md#network-access) |
| `CODEKB_OAUTH_CIMD_TIMEOUT_SECONDS` | `5` | Seconds the fetch of a client's metadata document may take in all |
| `CODEKB_OAUTH_CIMD_MAX_BYTES` | `65536` | Largest metadata document accepted, in bytes |
| `CODEKB_OAUTH_CIMD_CACHE_SECONDS` | `300` | Seconds a validated metadata document is reused before it is fetched again. A changed redirect URI takes this long to be noticed |
| `CODEKB_GIT_CREDENTIALS_PROVIDERS` | `github` | Add `gitlab`, `bitbucket` or `azure_devops`, or set `NONE` for public repositories only. Any other value stops startup |
| `CODEKB_GITHUB_CUSTOM_HOST`, `CODEKB_GITLAB_CUSTOM_HOST`, `CODEKB_BITBUCKET_CUSTOM_HOST` | unset | You run your own Git server, e.g. `https://github.example.com`. Add its host to `CODEKB_ALLOWED_GIT_HOSTS` too |
| `CODEKB_AZURE_DEVOPS_CUSTOM_HOST` | unset | Reserved. Azure DevOps Server is not supported; a value stops startup |
| `CODEKB_ALLOW_PRIVATE_GIT_ADDRESSES` | `false` | Your Git server's name resolves to a private address |
| `CODEKB_ALLOW_CREDENTIALS_IN_GIT_URL` | `false` | You need private repositories without the KMS key. See [Security](security.md#git-credential-storage) |
| `CODEKB_ZIP_UPLOAD_ENABLED` | `true` | You want Git URLs only |
| `CODEKB_OVERVIEW_GENERATION_ENABLED` | `true` | You want to stop users generating Space and Hyperspace Overviews |
| `CODEKB_BUSINESS_RELEVANCE_ENABLED` | `true` | You want every function described. New spaces can't turn on "Omit low business relevance", and spaces that already have it are refreshed without scoring |
| `CODEKB_AGENT_HOPPER_ENABLED` | `true` | You want to turn off Agent Hopper, the web chat (both chat and impact analysis). MCP tools are unaffected |
| `CODEKB_MAX_SYMLINKS` | `10000` | Symbolic links resolved per scan or upload; the rest are skipped and reported. See [Symbolic links](#symbolic-links) |
| `CODEKB_EXCLUDE_PATTERNS_EXTRA` | unset | You want to skip more files, e.g. `*.min.js,vendor/`. See [the FAQ](faq.md#how-do-exclusion-patterns-work) |
| `CODEKB_SUMMARIZATION_CONCURRENCY` | `40` in `.env.example`, `1` if unset | Analysis is slow (raise it) or Bedrock throttles (lower it) |
| `CODEKB_PIPELINE_POOL_SIZE` | `32` | Background jobs one process runs at once. Further job requests get HTTP 429. Lower it if memory runs out |
| `CODEKB_MAX_CACHED_SPACES` | `50` | Spaces kept in memory. Lower it when large spaces consume too much memory |
| `CODEKB_SOURCE_CACHE_MAX_SIZE_GB` | `10` | GiB used by extracted source trees under `/tmp/codekb`; active pipeline working trees are additional |
| `CODEKB_SOURCE_CACHE_REFRESH_CHECK_TTL_HOURS` | `4` | How long a replica may trust cached source and knowledge-base data before checking S3 for a refresh by another replica |
| `CODEKB_SUMMARIZATION_FAIL_AFTER_STALE_S` | `43200` | Seconds without progress before the next detailed status check marks an interrupted job failed |
| `CODEKB_BEDROCK_READ_TIMEOUT` | `3600` in `.env.example`, `1800` if unset | Seconds to wait for one Bedrock response |
| `CODEKB_ROOT_PATH` | unset | CodeKB is served under a path prefix. See [Deploying to AWS → Network](deployment.md#network) |
| `CODEKB_TRUSTED_HOSTS` | unset | Extra host names the app accepts besides loopback, comma or space separated (`security.trusted_hosts`) |
| `CODEKB_BIND_HOST`, `CODEKB_BIND_PORT` | `127.0.0.1`, `8000` | Address of the `codekb-api` development entry point only; the container starts uvicorn itself (`server.bind_host`, `server.bind_port`) |
| `CODEKB_PUBLIC_DOMAIN`, `CODEKB_COGNITO_APP_CLIENT_IDS`, `CODEKB_COGNITO_IDP_NAME` | unset | Sign-in settings. See [Deploying to AWS → Sign-in](deployment.md#sign-in) |
| `CODEKB_LOG_LEVEL` | `WARNING` in `.env.example`, `INFO` if unset | `DEBUG` adds truncated payload dumps; see [Logs](#logs) |
| `CODEKB_THIRD_PARTY_LOG_LEVEL` | `WARNING` | Level for the AWS SDK, HTTP client and Strands loggers. `DEBUG` logs every AWS request and response |

## Audit log and saved chats

Audit entries and saved chats hold personal data, so both have a retention period. Once a day, one replica runs the retention job at the time in `CODEKB_RETENTION_RUN_AT_UTC`. It deletes every audit day that is older than `CODEKB_AUDIT_RETENTION_DAYS` and every chat that was last updated more than `CODEKB_CHATS_RETENTION_DAYS` days ago. The job is the only way audit entries are removed. If a replica stops mid-run, the next day's run deletes whatever is still past its period.

The knowledge-base bucket is versioned. A deleted entry or chat therefore stays readable as a noncurrent version until a lifecycle rule expires it. The reference deployment expires noncurrent versions under `audit/` and `chats/` after one day; for a reused bucket, see [Reuse existing storage](deployment.md#reuse-existing-storage-or-a-user-pool).

## Symbolic links

A link is never followed out of the repository or the uploaded zip, and a zip
upload never creates a link on disk. A link whose target is inside the source is
not analysed again: the target is analysed at its own path. Every link is listed
with a reason (`alias`, `outside_root`, `loop`, `broken`, `target_excluded`,
`too_many_links`) in the knowledge base metadata (`skipped_links`, at most 1,000
entries), and the space status reports `skipped_link_count`.

## COBOL grammar

`TREE_SITTER_LANGUAGE_PACK_LIBS_DIR` names the directory that holds the COBOL
grammar library. The image sets it. A source run sets it after fetching the
library; see [How the image is built](development.md#how-the-image-is-built).
The library reads it directly: it is not an application setting.

## Azure DevOps

Allow the hosts, for example
`CODEKB_ALLOWED_GIT_HOSTS=github.com,dev.azure.com,visualstudio.com` (an entry
also allows its subdomains, which covers `{org}.visualstudio.com`). Use the
HTTPS clone URL without the user name Azure DevOps puts before `@`:
`https://dev.azure.com/{org}/{project}/_git/{repo}` or
`https://{org}.visualstudio.com/{project}/_git/{repo}`.

For private repositories add `azure_devops` to
`CODEKB_GIT_CREDENTIALS_PROVIDERS`. Each user saves a personal access token with
Code (Read) and User Profile (Read). The token has to be valid for every
organisation of the account, because CodeKB lists the organisations to check
permissions. Read access follows the repository; refresh, delete and overview
regeneration need the Edit policies or Manage permissions right on it.

## Language path patterns

Mainframe members often have no extension. `analysis.language_path_patterns`, or
`CODEKB_ANALYSIS_LANGUAGE_PATH_PATTERNS` holding the same list as JSON, gives
such members a language by their path in the repository:

```json
[{"pattern": "COBOL.SRC/*", "language": "cobol"}, {"pattern": "zos/asm/*", "language": "hlasm"}]
```

- `pattern` uses the exclusion-pattern syntax without `!`, at most 512 characters.
- `language` is a key of `supported_languages` or `unsupported_languages`.
- The list holds at most 200 entries. An invalid entry stops the service at
  start-up, with the entry's position and reason in the log.
- A file's language is decided in this order: exclusions, then the path patterns
  (the first match wins), then the extension, then the content for languages that
  are recognised by content.
- The list is recorded on a space when it is created and kept for its life; a
  change applies to spaces created afterwards.
- A space can add its own patterns under Space settings, or with
  `PUT /api/spaces/{space_id}/language-patterns`. They are matched before the
  deployment list and apply on the next refresh, to unchanged files too.

## Per-repository exclusions (`.codekbignore`)

A repository can exclude more files from analysis with a `.codekbignore` file at
its root. Its patterns apply to that repository only, on top of the exclusions in
`default.yaml` and `CODEKB_EXCLUDE_PATTERNS_EXTRA`. Both the first analysis and
every refresh read the file, so an edit takes effect at the next refresh.

```text
# generated code
generated/
!generated/keep.py
```

- The syntax is the one of `analysis.exclude_patterns` in `default.yaml`: a pattern
  without a slash matches a name at any depth, one with a slash is anchored to the
  repository root, `**` spans directories, and a trailing `/` matches directories
  only.
- Blank lines and lines starting with `#` are ignored. Write `\#` or `\!` to match
  a name that starts with `#` or `!`.
- A line starting with `!` re-includes what it matches. The last matching line
  wins, so put the `!` line after the line it overrides. `!` works only in
  `.codekbignore` (and in space-level patterns); in `analysis.exclude_patterns` and
  `CODEKB_EXCLUDE_PATTERNS_EXTRA` a `!` stays an ordinary character.
- A `!` line re-includes a file even when its directory is excluded. This differs
  from Git, where a file cannot be re-included once its parent directory is
  excluded. A `!` pattern without a slash, such as `!*.py`, keeps every excluded
  directory open to the walk, so the analysis is slower.
- Character classes (`[abc]`) and `..` segments are rejected. A line longer than 512
  characters is rejected. Only the first 64 KiB and 1,000 lines are read. A symbolic
  link named `.codekbignore` is ignored.
- Rejected lines do not stop the analysis. The space status lists the accepted lines in
  `repository_ignore_patterns` and the rejected ones, with their line numbers, in
  `ignore_file_errors`. Neither field is present for a repository without the file.

A repository without a `.codekbignore` is analyzed exactly as before.

### Space-level patterns

A user who can change a space can add patterns that apply to that space only. They use the same
syntax, including `!`, and are evaluated after the repository's `.codekbignore`, so they have
the last word. `GET /api/spaces/{space_id}/ignore-patterns` lists the deployment, repository and
space patterns, and `PUT` replaces the space list (the body is `{"space": [...]}`, at most 200
lines of at most 512 characters). Blank lines and `#` comments are not stored. A rejected line
answers `422` with its position in `invalid_lines` and nothing is saved. The change applies from
the next refresh, and a save while another operation holds the space answers `409`.

## Models

CodeKB sends every generation request using the Anthropic Messages format. The
supported path is Claude; the default is Claude Opus 4.6:

```bash
CODEKB_BEDROCK_MODEL_ID=us.anthropic.claude-opus-4-6-v1
```

Use an inference-profile prefix (`us.`, `eu.`, `apac.`) available from
`CODEKB_BEDROCK_REGION`. Other Claude models can have different token limits and
accepted thinking settings. CodeKB can parse Qwen-style responses, but the
repository doesn't contain an end-to-end Qwen invocation test, so treat that path
as experimental rather than supported.

`CODEKB_BEDROCK_MAX_TOKENS` (65,000 in `.env.example`) must not exceed the
selected model's output limit. For example, a model capped at 64,000 requires a
lower value. The startup check reports a value the model rejects.

The embedding model, Titan Text Embeddings V2, can't be changed because the
vector index is built for its dimensions.

## Thinking, effort and per-workload models

CodeKB uses the model for four workloads: `SUMMARIZATION` (component
descriptions), `BUSINESS_CONTEXT` (one vocabulary call per analysis), `OVERVIEW`
(Space and Hyperspace Overviews) and `CHAT` (Agent Hopper). Each workload can
override the shared settings:

| Setting | Shared | Per workload |
| --- | --- | --- |
| Model | `CODEKB_BEDROCK_MODEL_ID` | `CODEKB_<WORKLOAD>_MODEL_ID` |
| Max output tokens | `CODEKB_BEDROCK_MAX_TOKENS` | `CODEKB_<WORKLOAD>_MAX_TOKENS` |
| Thinking type | `CODEKB_LLM_THINKING` | `CODEKB_<WORKLOAD>_THINKING` |
| Effort | `CODEKB_LLM_EFFORT` | `CODEKB_<WORKLOAD>_EFFORT` |

- Business context and chat have their own max tokens (2,048 and 16,000), so the
  shared value doesn't change them.
- A workload with its own model doesn't inherit the shared thinking and effort,
  because a value one model accepts can be rejected by another.
- CodeKB sends thinking and effort values to Bedrock unchanged. Which values a
  model accepts is listed under
  [adaptive thinking](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-messages-adaptive-thinking.html)
  in the Bedrock documentation. Thinking tokens are billed as output.
- When the chat's thinking type is `adaptive`, Agent Hopper shows the model's
  summarized reasoning.
- `CODEKB_BEDROCK_REASONING` and `CODEKB_BEDROCK_REASONING_BUDGET_TOKENS` are
  deprecated. Use `CODEKB_CHAT_THINKING`, which wins when both are set.

At startup CodeKB sends one short request per distinct model and settings
combination, and refuses to start if Bedrock rejects one. Missing credentials,
throttling or an outage only log a warning. Set `CODEKB_LLM_STARTUP_CHECK=false`
to skip the requests. The **Settings** page shows each workload's effective
settings.

### Choosing a model for a chat

`CODEKB_LLM_ALLOWED_MODELS` (default empty) lists the model ids an Agent Hopper
chat request can name in `model_id`, separated by commas or newlines, with no
whitespace inside an id. The model each workload uses is always allowed, so an
empty list allows only those. Any other id is refused with HTTP 400. A model
chosen this way, like a workload with its own model, doesn't inherit the shared
thinking and effort; it uses the workload's own values or the model's default.
`GET /api/config` returns the allowed list and each workload's default model,
and the chat's done event names the model that answered.

At startup CodeKB also sends one short request to each allowed model, with the
chat workload's settings, and refuses to start if Bedrock rejects one. In the
CDK deployment every allowed id must be covered by the task role's Bedrock
grant (Anthropic Claude foundation models and this account's inference
profiles); an id outside it is reported at startup as an access error.

### Choosing a model for a space

A user who can change a space chooses one of the allowed models for it with
`PUT /api/spaces/{space_id}/settings` and the body `{"model_id": "<id>"}`; `null` clears the
choice. The answer names the choice and the model the space's runs use. An id that isn't
allowed is refused with HTTP 400 and nothing is saved. The space's summaries and overview
documents use the chosen model from the next run, and the change is audited as
`space.settings.model`. A refresh or overview run of a space whose chosen model has since left
the allowed list fails with `[settings] model '<id>' is no longer allowed`; it never falls back
to the default.

## AI gateway

A deployment can send text-generation calls (summaries, business context, overviews
and Agent Hopper chat) through an AI gateway it runs, instead of to Bedrock. The
gateway must accept the Bedrock runtime API (`bedrock_compatible`) over HTTPS. CodeKB
signs the request with its AWS credentials as usual and adds the gateway key in a
header. Embeddings and the startup model check still call Bedrock directly.

| Variable | Default | Change it when |
| --- | --- | --- |
| `CODEKB_LLM_GATEWAY_ENABLED` | `false` | You run a gateway and want generation calls to go through it |
| `CODEKB_LLM_GATEWAY_BASE_URL` | unset | Required with the gateway. An `https` URL with a host. Startup fails otherwise |
| `CODEKB_LLM_GATEWAY_API_KEY_ENV` | unset | Required with the gateway. The *name* of the environment variable that holds the gateway key, never the key. Startup fails when that variable is not set |
| `CODEKB_LLM_GATEWAY_API_KEY_HEADER` | `x-api-key` | Your gateway reads the key from another header |
| `CODEKB_LLM_GATEWAY_PROTOCOL` | `bedrock_compatible` | Only `bedrock_compatible` is supported; any other value stops startup |

In the CDK deployment the key comes from Secrets Manager: see
`CODEKB_LLM_GATEWAY_API_KEY_SECRET_ARN` under [Deploying to AWS](deployment.md#settings).

The guardrail stays on. A gateway signs the onward call with its own credentials, so
Bedrock does not evaluate the guardrail for it and the IAM policy of the CDK
deployment does not apply. CodeKB therefore calls `ApplyGuardrail` on the text it
sends and on the text it receives, and sends and uses the masked text when the
guardrail only anonymized. It refuses the call only when the guardrail blocks, with
the error "The request was blocked by the content guardrail." or "The answer was
blocked by the content guardrail.". Startup fails when the guardrail is on and a
workload's model path would not apply it. With `CODEKB_BEDROCK_GUARDRAIL_ENABLED=false`
the gateway starts with the same warning as the direct path, and text is not masked.

Chat text is held until each answer block is complete and checked, so it arrives in
blocks instead of word by word. Timeouts and retries are the ones each call already
uses. While the gateway is down, a call fails with "The AI gateway could not be
reached." after those retries; after 5 consecutive failures every generation call fails
at once, and one call per minute is let through to find out whether the gateway is
back. The CDK task role already allows `bedrock:ApplyGuardrail` on the guardrail.

## Agent Hopper instructions and vocabulary

A deployment can add its own instructions to the Agent Hopper system prompts and give
Agent Hopper a vocabulary of terms with their meanings. Both are empty by default, and
with both empty the prompts are exactly the ones CodeKB ships.

| Variable | Default | Change it when |
| --- | --- | --- |
| `CODEKB_AGENT_CUSTOM_INSTRUCTIONS` | empty | You want Agent Hopper to follow house rules, such as the language or tone of answers. Text, newlines allowed, at most 8000 characters |
| `CODEKB_AGENT_VOCABULARY` | empty | Your organisation uses terms the model would misread. One `term: meaning` per line, for example `PSP: payment service provider` |

The instructions follow the line that names the loaded spaces, under the heading
"Deployment instructions", and the vocabulary follows under "Glossary", one line per term
sorted by term. Both apply to chat and impact analysis. Limits, checked at startup (the
service refuses to start and names the setting): at most 200 terms, a term of 1 to 80
characters, a meaning of 1 to 500, terms unique ignoring case, and no text that looks like
a CodeKB data marker. Line breaks inside a term or meaning become spaces.

Set the same keys as `agent.custom_instructions` and `agent.vocabulary` in
`backend/src/core/default.yaml` to use a YAML mapping (`PSP: payment service provider`)
when you build your own image. CodeKB has no configuration override file.

This text is trusted instruction from the deployment operator. It is not treated as
repository content, so write only what you want the model to follow. It reaches the model
provider with every chat, so keep secrets out of it. Startup logs only the number of
characters and terms, never the text.

## Coordination

Replicas coordinate only through the knowledge-base bucket. Each space has a lock
object (`spaces/<space_id>/lock.json`) that a running operation holds and renews. If
its replica dies, the space is free again once the lock expires, and another replica ends
the interrupted run, or resumes it when it wrote a checkpoint.

| Variable | Default | Change it when |
| --- | --- | --- |
| `CODEKB_LOCK_LEASE_SECONDS` | `120` | Seconds a lock stays valid without renewal, so the longest a crashed replica keeps a space busy. Must be more than twice `CODEKB_LOCK_RENEW_SECONDS`, or startup fails. Raise it if replica clocks differ by more than a few seconds |
| `CODEKB_LOCK_RENEW_SECONDS` | `30` | Seconds between lock renewals by a running operation |
| `CODEKB_LOCK_STOP_POLL_SECONDS` | `5` | Seconds between a running operation's checks for a stop request |
| `CODEKB_SWEEPER_INTERVAL_SECONDS` | `60` | Seconds between the sweeps in which a replica looks for runs whose lock ran out because their container died. A run is ended within `CODEKB_LOCK_LEASE_SECONDS` plus this long |
| `CODEKB_SCHEDULER_ENABLED` | `true` | You do not want this replica to start scheduled refreshes. At least one replica with it on must be running at a slot's time |
| `CODEKB_SCHEDULER_TICK_SECONDS` | `60` | Seconds between the checks for scheduled refreshes that are due |
| `CODEKB_SCHEDULER_CATCH_UP_SECONDS` | `300` | A slot missed by more than this many seconds because no replica was running is not run later. Raise it to tolerate longer restarts |
| `CODEKB_SCHEDULER_SLOT_RETENTION_DAYS` | `7` | Days the records of past slots (`spaces/<id>/schedule-slots/`) are kept |
| `CODEKB_SHUTDOWN_DEADLINE_SECONDS` | `20` | Seconds a replica that received `SIGTERM` spends recording its running analyses and refreshes as failed (reason `shutdown`) before it exits. Give the container at least 5 seconds more between `SIGTERM` and `SIGKILL` |
| `CODEKB_REFRESH_RESUME_ENABLED` | `true` | You want a refresh interrupted by a shutdown, a restart or a killed container to end `REFRESH_FAILED` instead of continuing from its last completed phase on another replica |
| `CODEKB_ANALYSIS_RESUME_ENABLED` | `true` | You want an interrupted first analysis (restart, deployment, killed container) to end `FAILED` as before instead of continuing from its last completed phase on another replica |

## Webhooks

A push webhook is signed with a secret that belongs to one space. `PUT /api/spaces/{id}/webhook`
creates or replaces it and shows it once; CodeKB keeps it sealed with the KMS key in
`CODEKB_GIT_CREDENTIALS_KMS_KEY_ARN`, which must be set. A signed push to the tracked branch
then starts a refresh through `POST /api/webhooks/{provider}/{space_id}`; see
[Security → Webhooks](security.md#webhooks).

| Variable | Default | Change it when |
| --- | --- | --- |
| `CODEKB_WEBHOOK_MAX_BODY_BYTES` | `1048576` | Your provider sends push payloads larger than 1 MB. A larger delivery is refused with 413 before its signature is checked |
| `CODEKB_WEBHOOK_SECRET_CACHE_SECONDS` | `300` | Seconds a replica keeps an opened secret in memory, so a burst of pushes does not call KMS for each one. Lower it to keep secrets in memory for less time |

## Estimates

`POST /api/spaces/estimate` parses a repository or an uploaded archive, with the same exclusions
as an analysis, and reports its file and function counts and the tokens, cost and duration of the
first summarization, including one description per document section and API operation unless
`CODEKB_DOCUMENT_SUMMARIZE` is `false`. No model is called. The figures follow the assumptions below, which the
response lists; they are estimates to compare with the actual usage a space records, not
measurements.

| Variable | Default | Change it when |
| --- | --- | --- |
| `CODEKB_ESTIMATE_TOKENS_PER_DESCRIPTION` | `300` | Your descriptions come out longer or shorter than about 300 output tokens |
| `CODEKB_ESTIMATE_DESCRIPTIONS_PER_FUNCTION` | `1.0` | Retries and re-requests make the real run write more than one description per function |
| `CODEKB_ESTIMATE_CHARS_PER_TOKEN` | empty | You know your model's ratio. Empty counts two tokens per word of source, the basis the summarizer packs prompts by |
| `CODEKB_ESTIMATE_PRICE_INPUT_USD_PER_MILLION`, `CODEKB_ESTIMATE_PRICE_OUTPUT_USD_PER_MILLION` | empty | You want a cost in the estimate. Set both, in USD per million tokens; with either empty the cost is left out |
| `CODEKB_ESTIMATE_SECONDS_PER_REQUEST` | `6.0` | Measured requests take longer or shorter. The duration is the requests times this, divided by `CODEKB_SUMMARIZATION_CONCURRENCY` |
| `CODEKB_ESTIMATE_TTL_HOURS` | `24` | An estimate should stay readable for longer or shorter before it reads as gone |

## History

Each successful analysis or refresh adds one size point to the space: the time, the
commit, the component counts by type and language, the files, the lines and the
call-graph entries. `GET /api/spaces/{id}/trend` returns the points oldest first, for
anyone who can read the space. Deleting a space deletes its history. A space analysed
before this feature has no points until its next successful run. A refresh that finds
no new commit, and a run that fails, add none.

| Setting | Default | Change it when |
| --- | --- | --- |
| `history.max_points` | `1000` | The trend should return fewer points. The newest are kept |

## Documents and API specifications

Design documents and ADRs in Markdown, and OpenAPI 3 or Swagger 2 documents, are indexed as
components of the types `document` and `api_spec`: one per file and per level 1 or 2 section,
and one per specification and per operation.

| Setting | Default | Change it when |
| --- | --- | --- |
| `analysis.documents.include_globs` (`CODEKB_DOCUMENT_INCLUDE_GLOBS`, comma-separated, added to the list) | `docs/**`, `doc/**`, `adr`, `adrs`, `decisions` and `design` folders, `ARCHITECTURE.md`, `DESIGN.md` | Documents live elsewhere. Other Markdown files are not indexed |
| `analysis.documents.summarize` (`CODEKB_DOCUMENT_SUMMARIZE`) | `true` | `false` indexes the components without descriptions, so no model call is made and search does not find them |

Each section and operation is described by the summarization model, with the guardrail, when
the space is summarized. This adds model cost that the creation estimate does not include.

## Hyperspace proposals

Off by default. With `CODEKB_PROPOSALS_ENABLED=true`, once a day one replica reads the source
of every queryable space and proposes a hyperspace for spaces connected by a package name (one
space publishes it, another requires it) or by a URL whose path fits a route of another.
`GET /api/hyperspaces/proposals` lists a proposal only when every member still exists and the
caller can read it; `POST .../{proposal_id}/accept` creates the hyperspace and
`.../dismiss` hides it for good.

No request starts the computation. While the job is off the list is empty, and accepting or
dismissing an unknown id answers 404. Proposals written while the job was on stay listed and
can still be accepted or dismissed, but are no longer recomputed.

Both matches are guesses from text. Each piece of evidence names its `basis` and is marked
`ambiguous` when other spaces fitted too. Host names are not compared with deployments, and URLs
built from variables are not seen.

| Setting | Default | Change it when |
| --- | --- | --- |
| `proposals.enabled` (`CODEKB_PROPOSALS_ENABLED`) | `false` | Hyperspaces should be suggested, at the cost of a daily read of every space's source |
| `proposals.run_after_utc` | `03:00` | Another hour is quieter |
| `proposals.max_members` | `8` | Proposals should group more or fewer spaces |
| `proposals.max_files_per_space` | `2000` | Large repositories are read only in part |
| `proposals.max_run_seconds` | `1800` | The run stops before every space is read |

## Change impact

Settings of the [impact report](mcp.md#reading-an-impact-report).

| Setting | Default | Change it when |
| --- | --- | --- |
| `insight.max_results` (`CODEKB_INSIGHT_MAX_RESULTS`) | `2000` | Reports should list fewer or more affected components. A longer one is marked truncated |
| `insight.cache_entries_per_space` | `64` | Memory of repeated reports matters |
| `insight.coverage_max_depth` (`CODEKB_INSIGHT_COVERAGE_MAX_DEPTH`) | `10` | Tests reach the code they exercise through longer or shorter call chains |

### Unreachable components and test coverage

`GET /api/spaces/{space_id}/unreachable` lists callables that no entry point leads to, and
`GET /api/spaces/{space_id}/test-coverage` the tests that lead to each callable. Both read the
inferred call graph, so neither proves that code is dead or untested.

- Entry points are recognized from the declaration lines: routes and handlers of common Python,
  Java, Kotlin, NestJS, Express and Rails frameworks, tests, `main`, public exports and names
  used at module level. A handler of another framework is listed although it is used.
- Each unreachable item carries `caveats` that say why to doubt it. The response headers say
  when the list is truncated, the source could not be read, or a language was not evaluated
  (SQL, Terraform, CloudFormation, JCL and COBOL).
- "Covered" means that a test leads there in the graph. No test is run.

The default exclusions drop `test/`, `tests/` and `__tests__/`, so those tests are not indexed
and coverage answers `tests_indexed: false`. To index them, add these lines to the repository's
[`.codekbignore`](#per-repository-exclusions-codekbignore) and refresh the space. A line that
names only the directory, such as `!tests/`, does not bring its files back.

```text
!**/test/**
!**/tests/**
!**/__tests__/**
```

Indexed tests are also summarized and embedded, which adds model cost.

## Logs

CodeKB writes OpenTelemetry log records. `OTEL_LOGS_EXPORTER` is required and must
be `none` or `otlp`.

- **`none`** (the `.env.example` default): readable lines on the container's
  standard output. Read them with `docker logs -f <container>`.
- **`otlp`** to Amazon CloudWatch: uncomment the `OTEL_EXPORTER_OTLP_*` lines in
  `.env.example` and set the endpoint's region to `CODEKB_S3_REGION`, where
  `setup_aws.sh` created the `/codekb/otel` log group. Requests are signed with
  CodeKB's AWS credentials, and CodeKB won't start if it can't write to the group.
  Read them with `aws logs tail /codekb/otel --follow`.
- **`otlp`** to another backend: set `OTEL_EXPORTER_OTLP_LOGS_ENDPOINT` to its URL
  and put its API key in `OTEL_EXPORTER_OTLP_HEADERS`.

In CloudWatch, `x-aws-log-stream` is a prefix. CodeKB creates one stream per
container named `<prefix>/<date>/<container-id>` and starts a new one daily
(`OTEL_CLOUDWATCH_LOG_STREAM_ROTATION_MINUTES`, `0` for never). Retention is set
on the log group.
