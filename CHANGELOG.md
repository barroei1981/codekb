# Changelog

All notable changes to CodeKB are recorded in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
CodeKB is versioned as a single unit: one version covers the backend, frontend, and
infrastructure together.

## [Unreleased]

<!-- Add entries here as changes merge to main. Group them under the headings
     below (omit any that are empty). On release, rename this section to the new
     version with a date and start a fresh Unreleased section. -->
### Added
- CDK deployment: the optional backend settings (features, administrators, allowed models,
  AI gateway, Agent Hopper instructions, retention and tuning) are passed from the deploy
  shell to the service. The AI gateway key is injected from a Secrets Manager secret.
- Objective-C sources (`.m`) are analysed.
- Swift sources (`.swift`) are analysed.
- SQL scripts (`.sql`) are analysed; see [Languages](docs/languages.md#sql).
- Vue single-file components (`.vue`) are analysed through their script blocks.
- CloudFormation and SAM templates are analysed; see
  [Languages](docs/languages.md#cloudformation).
- Groovy sources and Gradle scripts (`.groovy`, `.gradle`) are analysed; see
  [Languages](docs/languages.md#groovy).
- Scala sources (`.scala`, `.sc`) are analysed: classes, traits, objects, enums, methods and
  their calls. Existing spaces pick the files up at their next refresh.
- Azure DevOps Services as a Git provider, with `azure_devops` in
  `CODEKB_GIT_CREDENTIALS_PROVIDERS` for private repositories.
- Symbolic links are followed once inside the source and otherwise skipped and reported
  (`skipped_link_count` in the space status); zip uploads that hold links are accepted.
- Space history: every successful analysis and refresh records one size point (time,
  commit, component counts by type and language, files, lines and call-graph entries),
  and `GET /api/spaces/{id}/trend` returns a readable space's points oldest first.
  Spaces analysed earlier have no points until their next successful run. The setting
  `history.max_points` limits the points returned (see
  [Configuration](docs/configuration.md#history)).
- Space export: `GET /api/spaces/{id}/export?format=json|md` downloads a readable
  space's components and overview as versioned JSON (`codekb.export.v1`) or as Markdown.
  Git URLs are exported without embedded credentials. A space that is not ready answers
  `409`, and a user who cannot read the space is refused.
- Model choice per space: `PUT /api/spaces/{space_id}/settings` stores one of the allowed models
  (`CODEKB_LLM_ALLOWED_MODELS`) for a space, or clears it with `null`; an id that is not allowed
  answers `400`. The space's refreshes and overview generation use it, `GET /api/spaces/{space_id}/status`
  returns it as `model_id`, and the change is audited as `space.settings.model`. See
  [Configuration](docs/configuration.md#choosing-a-model-for-a-space).
- Space-level ignore patterns: `GET /api/spaces/{space_id}/ignore-patterns` lists the deployment,
  repository and space patterns, and `PUT` replaces the space list for users who can change the
  space. Invalid lines answer `422` with their positions and nothing is saved; the change is
  audited as `space.settings.ignore_patterns` and applies from the next refresh. See
  [Configuration](docs/configuration.md#space-level-patterns).
- The reference deployment expires noncurrent versions under `audit/` and `chats/` after one day
  (two lifecycle rules on the knowledge-base bucket, `audit-noncurrent-expiry` and
  `chats-noncurrent-expiry`), so entries and chats deleted by retention or a purge stop being
  readable as previous versions. The bucket-wide rule is unchanged. A deployment that reuses its
  bucket adds the same rules ([Deploying to AWS](docs/deployment.md#reuse-existing-storage-or-a-user-pool)).
- Administrator purge: `DELETE /api/admin/users/{subject}/chats` deletes every saved chat of one
  user for administrators who hold `users:purge` (`CODEKB_ADMIN_SUBJECTS`,
  `CODEKB_ADMIN_GROUPS`) and answers `{"deleted": n}`; anyone else gets `403`. The call writes a
  `chats.purge` audit entry that names the hashed owner key, not the user.
- Retention for the audit log and saved chats: a daily job, run by one replica at
  `CODEKB_RETENTION_RUN_AT_UTC` (03:00 UTC by default), deletes audit days older than
  `CODEKB_AUDIT_RETENTION_DAYS` (365) and chats not updated for `CODEKB_CHATS_RETENTION_DAYS` (90).
  A value below 1 refuses startup.
- Saved Agent Hopper chats: `POST /api/agent/chat/stream` takes an optional `chat_id`, saves the
  conversation when the answer ends and returns its `chat_id` in the `done` event.
  `GET /api/agent/chats`, `GET /api/agent/chats/{chat_id}` and `DELETE /api/agent/chats/{chat_id}`
  list, reopen and delete the caller's own chats; another user's chat answers `404`. Chats are
  stored in the knowledge-base bucket under `chats/`, keyed by a salted hash of the user.
  `CODEKB_CHATS_ENABLED=false` saves nothing, and `CODEKB_CHATS_MAX_BYTES` caps one chat.
- Audit query API: `GET /api/audit` returns audit entries newest first for the administrators who
  hold `audit:read` (`CODEKB_ADMIN_SUBJECTS`, `CODEKB_ADMIN_GROUPS`), filtered by `space`, `user`,
  `action` and a time range (the last seven days by default, at most `CODEKB_AUDIT_QUERY_MAX_DAYS`,
  31 by default) and paged with `next_cursor`. Anyone else gets `403`. Each query writes an
  `audit.read` entry with its filters.
- Deployment instructions and a vocabulary for Agent Hopper: `CODEKB_AGENT_CUSTOM_INSTRUCTIONS` adds
  text to the system prompts and `CODEKB_AGENT_VOCABULARY` lists terms with their meanings as a
  glossary. Both are empty by default, which leaves the prompts unchanged, and startup fails on
  text over the limits or text that looks like a data marker.
- Agent Hopper chat requests can name a model with `model_id`, chosen from the models the
  deployment allows: the workload models plus `CODEKB_LLM_ALLOWED_MODELS`. Any other id is refused
  with 400. `GET /api/config` lists the allowed models and each workload's default, the chat
  response and its `done` event name the model that answered, and startup tries each allowed model.
- Optional AI gateway for text generation: with `CODEKB_LLM_GATEWAY_ENABLED=true`, summaries,
  business context, overviews and chat go to `CODEKB_LLM_GATEWAY_BASE_URL` (HTTPS, Bedrock
  runtime API) instead of Bedrock, with the key read from the variable named by
  `CODEKB_LLM_GATEWAY_API_KEY_ENV`. CodeKB applies the guardrail itself with `ApplyGuardrail`
  on what it sends and receives, sends the masked text and refuses a call only when the guardrail
  blocks, and startup fails when the guardrail is on but a workload would skip it. Embeddings stay
  on Bedrock. Also new: `CODEKB_LLM_GATEWAY_API_KEY_HEADER` and `CODEKB_LLM_GATEWAY_PROTOCOL`
  (only `bedrock_compatible`).
- A repository can exclude paths from analysis with a `.codekbignore` file at its
  root. It uses the syntax of the existing exclusion patterns and adds `!` to
  re-include a file under an excluded directory. Analysis and refresh both read it,
  and the space status records the accepted lines and the rejected ones. See
  [Configuration](docs/configuration.md#per-repository-exclusions-codekbignore).
- Estimate on the space: `POST /api/spaces` and `POST /api/spaces/upload` accept the `estimate_id` of
  a finished estimate of the caller. The space status then carries `estimate` (`estimate_id`,
  `created_at` and the estimate `result`) beside `token_usage`, and `GET /api/spaces/{id}/status`
  returns both, so the estimate can be compared with the actual usage. The estimate is deleted when
  it is used. For an uploaded archive the estimated archive is copied into the space's upload slot,
  so it is not uploaded a second time. An estimate that is another caller's, expired or unfinished
  is ignored and the space is created without it.
- Pre-analysis estimate: `POST /api/spaces/estimate` (`git_url` and `branch`, or the `estimate_id`
  of an archive sent to the URL from `POST /api/spaces/estimate/upload-url`) starts a short job in
  the pipeline pool and answers 202; `GET /api/spaces/estimates/{id}` returns the file count, the
  estimated input and output tokens, the cost at configured prices, the duration and the assumptions
  behind them, and `DELETE` cancels. The estimate parses the source with the exclusions of an
  analysis, `.codekbignore` included, and calls no model. New settings: `CODEKB_ESTIMATE_TOKENS_PER_DESCRIPTION`,
  `CODEKB_ESTIMATE_DESCRIPTIONS_PER_FUNCTION`, `CODEKB_ESTIMATE_CHARS_PER_TOKEN`,
  `CODEKB_ESTIMATE_PRICE_INPUT_USD_PER_MILLION`, `CODEKB_ESTIMATE_PRICE_OUTPUT_USD_PER_MILLION`,
  `CODEKB_ESTIMATE_SECONDS_PER_REQUEST` and `CODEKB_ESTIMATE_TTL_HOURS`. See
  [Configuration](docs/configuration.md#estimates).
- CDK deployment: CloudFront forwards the provider signature, token and event headers on
  `/api/webhooks/*` only, through a dedicated behavior and origin request policy, so push webhooks
  verify behind the reference deployment. `npm test` in `infra/cdk` now checks the synthesized
  template.
- CDK deployment: the WAF body-size limit of the Common rule set (8 KB) no longer applies to
  `/api/webhooks/`, so push payloads larger than that reach the container; every other managed
  rule and every other path are unchanged. The managed rule only counts, and a rule after the
  group blocks the oversize label outside the webhook path.
- Push webhooks: a push to the branch a space tracks starts a refresh. `PUT
  /api/spaces/{id}/webhook` (change rights; Git-sourced spaces on GitHub, GitLab or Bitbucket;
  needs `CODEKB_GIT_CREDENTIALS_KMS_KEY_ARN`) creates or replaces the space's webhook secret and
  shows it once with the webhook URL; only a KMS-sealed copy is stored. `POST
  /api/webhooks/{provider}/{space_id}` is a public route that accepts a delivery only with the
  provider's signature or token (HMAC-SHA256 for GitHub and Bitbucket, the token for GitLab). A
  wrong signature is refused with 401, logged and audited, and starts nothing. Other branches and
  events are acknowledged and ignored, a body over `CODEKB_WEBHOOK_MAX_BODY_BYTES` is refused
  with 413, and pushes that arrive while the space is busy start one follow-up refresh when it
  is free. Refreshes started this way are audited as `webhook:<provider>`. The secret, the
  signature and the payload never reach the logs, the status response or the audit log. New
  settings: `CODEKB_WEBHOOK_MAX_BODY_BYTES` and `CODEKB_WEBHOOK_SECRET_CACHE_SECONDS`.
- `codekb` command-line client in `clients/cli` (a separate Python project, not in the container
  image): `codekb login` signs in through the OAuth relay with PKCE and a loopback redirect
  (optionally with a Client ID Metadata Document), `codekb spaces list` and
  `codekb query <tool>` run the MCP tools and print text or JSON, `CODEKB_TOKEN` and
  `CODEKB_URL` serve CI, and the exit code says what failed (1 usage, 2 authentication, 3
  server or network). A packaged skill file describes the commands to an AI coding assistant.
- Opt-in `CODEKB_AUTHN_MODE=proxy_jwt`: CodeKB takes identity from a signed JWT that your own
  proxy puts in a configured header (`CODEKB_AUTHN_PROXY_HEADER`, default `X-CodeKB-Identity`),
  verified against `CODEKB_AUTHN_PROXY_JWKS_URL`, `CODEKB_AUTHN_PROXY_ISSUER` and
  `CODEKB_AUTHN_PROXY_AUDIENCE`, so per-space and per-hyperspace read and change rights apply to
  that user. A missing or invalid token is refused, the header is ignored in the default mode,
  and startup fails without the settings. Also new: `CODEKB_AUTHN_PROXY_SUBJECT_CLAIM`,
  `CODEKB_AUTHN_PROXY_EMAIL_CLAIM`, `CODEKB_AUTHN_PROXY_GROUPS_CLAIM` and
  `CODEKB_AUTHN_PROXY_ALGORITHMS`.
- MCP clients can sign in with a Client ID Metadata Document: an `https` URL as `client_id` is
  fetched (no redirects, 5 seconds, 64 KB, public addresses only, port 443), validated against
  the requested redirect URI and then handled like any other sign-in. Anything else that looks like
  a URL, an unreachable or invalid document, or a host on a private address is refused with
  `invalid_client`. Dynamic client registration is unchanged, and the authorization server metadata
  lists `client_id_metadata_document_supported`. New settings: `CODEKB_OAUTH_CIMD_ENABLED`,
  `CODEKB_OAUTH_CIMD_TIMEOUT_SECONDS`, `CODEKB_OAUTH_CIMD_MAX_BYTES` and
  `CODEKB_OAUTH_CIMD_CACHE_SECONDS`.
- MCP sign-in works without sticky sessions: the pending OAuth handshake is kept in the
  knowledge-base bucket under `oauth-relay/` for ten minutes (`CODEKB_OAUTH_RELAY_TTL_SECONDS`),
  so any replica can complete it, and a replica restart needs no new login. A callback is
  honoured once; a `state` value already in use is refused with `invalid_request`; an
  unavailable bucket answers 503 `temporarily_unavailable`. Records nobody used are removed
  hourly by every replica. The sign-in logs carry a short hash of `state` instead of its
  prefix, and the token proxy to Cognito has an explicit 10-second timeout.
- Scheduled refresh: `PUT /api/spaces/{id}/schedule` (daily, or weekly on a weekday, at a UTC
  time; change rights; Git-sourced spaces only) and `DELETE` to remove it. The schedule shows
  in `GET /api/spaces/{id}/status` as `refresh_schedule`. Every replica checks the schedules
  and exactly one starts each due refresh; a slot that finds the space busy, the pool full or
  the space not ready is skipped, and a slot missed for more than
  `CODEKB_SCHEDULER_CATCH_UP_SECONDS` is not run later. Scheduled refreshes are audited as
  `system:scheduler`. New settings: `CODEKB_SCHEDULER_ENABLED`, `CODEKB_SCHEDULER_TICK_SECONDS`,
  `CODEKB_SCHEDULER_CATCH_UP_SECONDS` and `CODEKB_SCHEDULER_SLOT_RETENTION_DAYS`.
- A sweeper on every replica, at start-up and every `CODEKB_SWEEPER_INTERVAL_SECONDS`
  (default 60), takes over a run whose lock ran out because its container died. A run that
  wrote a checkpoint, and one handed over at shutdown, resumes on the replica that wins the
  take-over, for a refresh and for a first analysis. Any other run is recorded failed with
  `failure_reason` `lease_expired`, within about three minutes instead of the 12-hour
  check. A stop requested while a run waits for its resume now ends it stopped without
  starting it.
- A replica that receives `SIGTERM` records its running analyses and refreshes as failed
  with `failure_reason` `shutdown` before it exits, within
  `CODEKB_SHUTDOWN_DEADLINE_SECONDS` (default 20 seconds), and releases their locks. A run
  that wrote a resume checkpoint is marked `resume_pending` and its lock is handed over so
  another replica can continue it. The new setting `CODEKB_REFRESH_RESUME_ENABLED` switches
  the hand-over of a refresh off. Each lock is listed under `run-leases/` in the
  knowledge-base bucket.
- Space lock core: a per-space lease kept in the knowledge-base bucket with S3
  conditional writes, with its settings `CODEKB_LOCK_LEASE_SECONDS`,
  `CODEKB_LOCK_RENEW_SECONDS` and `CODEKB_LOCK_STOP_POLL_SECONDS` (see
  [Configuration](docs/configuration.md#coordination)).
- Every space-changing operation (analysis, zip upload analysis, refresh, overview
  generation and delete) takes the space lock for the whole run. A second
  operation on the same space is refused with `409` and the body `{"detail", "reason":
  "space_busy", "operation", "since"}`, and `GET /api/spaces/{id}/status` reports the
  holder in a new `lock` field (`null` when the space is free). If the lock cannot be
  read or written, the operation answers `503` and starts nothing. The space listing
  skips a prefix that holds only a lock record. The Replicas section of the
  deployment guide now describes the lock.
- Stop a running analysis or refresh: `POST /api/spaces/{id}/stop` (change rights) asks the
  run that holds the space to stop at its next safe point and answers `202` with
  `{"stopping": true, "operation": "<operation>"}`, or `200` with `{"stopping": false,
  "reason": "nothing_to_stop"}` when nothing stoppable is running. A refresh checks for a
  stop before each step and between summarization batches; it ends with the new status
  `STOPPED`, deletes the vectors it added and leaves the space's previous knowledge base
  and commit untouched, so the space stays queryable and can be refreshed again. A stop
  requested after the knowledge base was swapped is ignored. A first analysis (from a
  repository or an upload) checks after acquiring the source, after analyzing, after the
  business context, between summarization batches and before finalizing; it ends `FAILED`
  with the error "Analysis stopped by user." and `stop_reason` `stopped`, because a new
  space has no previous knowledge base to keep. A `STOPPED` space can be searched, queried by
  the agent and added to a hyperspace like one whose refresh failed. Each request is audited as
  `space.stop`.
- Deployment permissions: the settings `CODEKB_ADMIN_SUBJECTS` and
  `CODEKB_ADMIN_GROUPS` name the Cognito users and groups that hold the permissions
  `audit:read` and `users:purge`, and `GET /api/config` returns the ones the caller
  holds in a new `permissions` field. With neither setting, nobody holds them (see
  [Configuration](docs/configuration.md#settings-to-decide-on)).
- Audit log for space and hyperspace changes: creating a space (from a repository or
  an upload), refreshing it, generating its overview and deleting it, and creating,
  updating and deleting a hyperspace or generating its overview, each write an audit
  entry before the change starts (`allowed`) and one when it ends (`succeeded` or `failed`);
  a request refused for lack of access, or because another operation holds the space,
  writes a `denied` entry. An entry holds the actor, action, object, time, outcome and
  request id. Entries are stored one object each, write-once, under `audit/` in the
  knowledge-base bucket, with no identity in the key, and the product has no way to
  change or delete them. If an entry cannot be written before a change, the request
  answers `503` and starts nothing. Reading the log and retention follow separately.

- Refresh resume from a checkpoint: a refresh that holds the space lock records a checkpoint
  in the knowledge-base bucket after its clone and after each later phase, with the outputs
  the following phases need and every summarization batch with the tokens spent so far, and
  deletes it when the run ends. The lock record shows that a checkpoint exists. A replica
  that takes over the expired lock of such a refresh can continue it: it clones again at the
  commit the first run recorded, restores the parsing, merge and call graph outputs, describes
  only the components not yet described and continues with the vector deletes and the
  knowledge base swap, so the result equals an uninterrupted run. The status of a continued
  run carries `resumed` and `resumed_at`. A checkpoint written by other backend code is
  discarded and the refresh starts again from HEAD. Nothing starts a resume yet: the
  sweeper for expired locks follows separately.

- First-analysis resume from a checkpoint: a git or zip upload analysis that holds the space
  lock records `spaces/{id}/analysis-checkpoint.json` in the knowledge-base bucket before it
  acquires its source and after the acquire, business context and analyze phases, with the
  ETag of the stored source archive, and each summarization batch with the components stored
  and the tokens spent. It deletes them when the run ends. A replica that takes over the
  expired lock of such an analysis can continue it from its last completed phase: it restores
  the source from the stored archive (fetching the recorded commit only when the archive is
  gone), reuses the exported knowledge base and the recorded business context, and describes
  only the components not yet described, so the result equals an uninterrupted run. When the
  source can no longer be restored the analysis ends `FAILED` with `failure_reason`
  `resume_source_unavailable` and no model call. The new setting `analysis.resume.enabled`
  (`CODEKB_ANALYSIS_RESUME_ENABLED`, default `true`) switches the resume off. Nothing starts a
  resume yet: the sweeper for expired locks follows separately.
- Mainframe sources: COBOL programs, sections, paragraphs and copybooks, and JCL jobs, steps,
  procedures and DD statements are analysed, with links from `COPY`, literal `CALL` and JCL
  program and procedure references; see [Languages](docs/languages.md#cobol).
- Language path patterns give extensionless members a language, for the deployment
  (`CODEKB_ANALYSIS_LANGUAGE_PATH_PATTERNS`) or per space
  (`GET`/`PUT /api/spaces/{space_id}/language-patterns`); see
  [Configuration](docs/configuration.md#language-path-patterns).
- Design documents, ADRs and OpenAPI documents are indexed and linked to the code they name;
  see [Configuration](docs/configuration.md#documents-and-api-specifications).
- Change impact: `POST /api/spaces/{id}/impact`, the same for hyperspaces, the MCP tool
  `impact_of_change` and `codekb impact` list the callers that a diff or component can affect.
  Every link is inferred from names; see [MCP](docs/mcp.md#reading-an-impact-report).
- `GET /api/spaces/{space_id}/unreachable` and `GET /api/spaces/{space_id}/test-coverage`
  list callables no entry point leads to and the tests that lead to each callable.
- Hyperspace proposals from shared package names and service calls, listed, accepted and
  dismissed under `/api/hyperspaces/proposals`. The daily job that computes them is off unless
  `CODEKB_PROPOSALS_ENABLED` is `true`; see
  [Configuration](docs/configuration.md#hyperspace-proposals).

### Fixed
- Call graphs no longer link a call on the own instance to another class, or a name to
  another language family. The next refresh of an existing Git space rebuilds its stored
  graph, also at an unchanged commit and without calling a model. Upload spaces keep
  their graph until they are created again.
- Semantic search returns results of equal distance in key order.
- A refresh that a user stopped is recorded in the audit log as `failed` (with the stop
  message) instead of `succeeded`, because the stopped refresh published nothing.
- Upgraded `fastapi` to 0.168.3 to address
  [GHSA-f56c-v883-vx8r](https://github.com/fastapi/fastapi/security/advisories/GHSA-f56c-v883-vx8r),
  a denial of service through quadratic processing of request parameters.
- Listing a source directory failed with a `ValueError` when the source cache root
  was reached through a symlink, such as `/tmp` on macOS, so the agent's directory
  listing did not work in a local run on macOS. Entries are now listed relative to
  the resolved root.

## [1.2.1] - 2026-12-13

### Added

- C# 14 extension blocks (`extension(Order o) { ... }` and the static form
  `extension(Order) { ... }`). Their methods and properties were missing from
  the index, and two `extension#<hash>` constructors appeared instead. Block
  members are now indexed under their static class, methods are marked as
  extension methods, and calls to them (`order.ToDto()`, `Order.Create()`) are
  linked by the block's receiver type, like classic `this`-parameter extension
  methods. Reads of extension properties (`order.IsBig`) get no call edge, as
  with other property reads.
- Korean UI (`ko`) in the language switcher, and Korean as an output language
  for generated descriptions and the Space Overview.
- `CODEKB_BUSINESS_RELEVANCE_ENABLED` (default `true`) turns off business
  relevance for the whole deployment. When `false`, the "Omit low business
  relevance" option on Create space is greyed out with a tooltip saying it's
  disabled on this instance, the API refuses to create a space with it (HTTP
  403), spaces that already have it are refreshed without scoring so every
  changed function is described, and the startup check skips the business
  context model.
- `CODEKB_AGENT_HOPPER_ENABLED` (default `true`) turns off Agent Hopper, the
  web chat, for the whole deployment, in both chat and impact analysis modes.
  When `false`, Agent Hopper is greyed out in the navigation and on its page,
  with a tooltip saying it's disabled on this instance, the chat endpoints
  return HTTP 403, and the startup check skips the chat model. MCP tools and
  Space Overview generation are unaffected.
- Summarization and first indexing log their figures as structured attributes,
  so a log backend can filter and add them up, as refresh already does:
  - `summarize.call`, per description call: `space_id`, `label`, `llm_s`,
    `input_chars`, `input_tokens`, `output_tokens`, `descriptions`, `outcome`.
  - `summarize.end`, per run: `space_id`, `duration_s`, `llm_calls`,
    `indexed`, `cached`, `skipped_low_business_relevance`, `coverage`,
    `input_tokens`, `output_tokens`, `total_tokens`, and `stopped_early` when
    the run stopped early.
  - `analyze.step`, per first-indexing step (`analyze_directory`,
    `build_call_graph`, `business_context`, `business_relevance`,
    `export_knowledge_base`): `space_id`, `step`, `duration_s`, plus the
    step's counts or tokens.

  The attribute `event` names each record. Message text is unchanged.

### Changed

- On Create space, Output language now comes first in Analysis options, and
  the "Experimental" badge marks only the business relevance option instead
  of the whole box.
- Upgraded the C# grammar (`tree-sitter-c-sharp`) from 0.23.5 to 0.24.0, which
  parses C# 14 extension blocks. On code without them, components and call
  edges are unchanged.

### Fixed

- Vue (`.vue`), Svelte (`.svelte`), Razor (`.razor`, `.cshtml`) and SQL
  (`.sql`) files are now counted among a space's skipped files. They were
  dropped without a count, so a Vue or Razor app could look fully indexed
  when it was only partly indexed (#127).
- Kotlin locals declared inside a property's value, such as a lambda
  (`val onPay = { val fee = ... }`), a `by lazy { }` block or a getter, were
  indexed as members of the class. One with the same name as a real member,
  or as another local, shared its id and replaced it, so the member lost its
  source, calls and description. They are no longer indexed. Functions of an
  anonymous object assigned to a property are still indexed. V2 spaces only.
- Spaces that don't score business relevance (created without
  `omit_low_business_relevance`) reported every function and method as tier
  `low` with score 0 in the space statistics, in component details from the
  MCP tools and REST API, and in vector metadata, as if no function mattered.
  An unscored component now has no relevance tier or score, and the statistics
  report no tiers. Spaces that score relevance are unchanged. Re-index a space
  to clear tiers stored by earlier releases.
- C# calls on a parameter typed with a class name (`void Ship(Order order)`)
  or on a local declared with `var x = new Order()` had no call-graph edge,
  because the receiver's type was not recognized. Both now resolve to the
  receiver type's method, so these calls and their callers appear in the call
  graph.
- A C# call on a receiver whose type name is declared by more than one type
  in the space (for example `Billing.Order` and `Shipping.Order`) was linked
  to whichever class was indexed first. Such a receiver is now left untyped
  and its call gets no edge, because the type can't be told apart without
  namespace resolution.
- C# extension-method calls were linked by method name alone to the first
  extension method indexed with that name, so when several shared a name (one
  `ToDto()` per type, or overloads in one static class), calls went to the
  wrong one and the others showed no callers. A call is now matched to the
  extension method whose `this` parameter has the receiver's type. A call on a
  type that no extension method with that name can accept, such as
  `List<int>.Add` when the only `Add` extension is for a repository class, gets
  no edge.

  Known limit: when the receiver's type is unknown (for example an injected
  field, a method result or a chained call) and several extension methods share
  the name, the call is still linked to the first one indexed, which can be
  wrong. This is deliberate: most C# receivers are still untyped, and adding no
  edge would drop more correct edges than wrong ones. An extension method whose
  `this` type is an interface, a generic parameter or a base class still links
  when there is no exact match, because inheritance isn't tracked.

## [1.2.0] - 2026-12-01

### Added

- The C# parser indexes more of the language: enum members (as constants),
  delegates (as interfaces), and a positional record's parameters (as member
  variables), so these symbols appear in the catalog alongside the rest.
- Strict coverage gate for summarization: a run now fails with
  `incomplete_coverage` when an eligible function or method is left without a
  generated description, instead of completing with silent gaps. Coverage (N/N)
  is surfaced on the pipeline status.
- English and Japanese UI, with a language switcher in the header that is
  remembered in the browser. New spaces can set an output language for
  generated descriptions and the Space Overview (`analysis_language`,
  `overview_language`), and refresh keeps it. The overview language can also be
  chosen when generating or regenerating an overview.

### Changed

- The `list_spaces` and `list_hyperspaces` MCP tools return one page at a time
  instead of every record, so they stay usable with thousands of spaces. Items
  carry only the fields needed to pick one (full detail stays in
  `get_space_details` / `get_hyperspace_details`), sorted by id with offset
  paging and `has_more` / `next_offset`. The page size is set by the server
  (`mcp.list_page_size`, default 100). The REST API is unchanged.
- The `find_component`, `show_component`, and `search_components` MCP tools
  return the generated business description instead of the heuristic
  placeholder text, matching the REST API and semantic search.
- Removed the `overwritten_components` statistic from `status.json` and the
  `get_stats` / `get_space_details` MCP tools. It always reported 0.

- Summarization sizes its input batches by an operator-configured token budget
  (`CODEKB_SUMMARIZATION_INPUT_TOKEN_BUDGET`) instead of a character ceiling, so
  a batch fits the model's context window. Oversized groups are split and
  reconciled adaptively, down to one function per call, and stop re-sending once
  a round makes no progress. Packed call-graph context uses a compact JSON
  format. Replaces `summarization.max_input_chars`.
- Raised the Bedrock output cap (`CODEKB_BEDROCK_MAX_TOKENS`) to 128000.

### Fixed

- C# member and parameter names were taken from the type when the type was a
  simple name (`DateTime CreatedAt` indexed as `DateTime`), which collapsed
  distinct members onto one id and lost source, calls, and descriptions for the
  rest. Names are now read from the declaration's `name` field.
- C# extension-method calls (`value.Slugify()`) were missing from the call
  graph; they now resolve to the extension method's definition.
- Kotlin extension properties were indexed without their receiver type, so
  `val Order.isEligible` got the same id as `fun isEligible` in the same file
  and replaced it, losing the function's source, calls, and description. The id
  now includes the receiver (`Order.isEligible`), as it already did for
  extension functions. V2 spaces only.
- Kotlin companion object members were indexed as class members, so a companion
  member and a class member with the same name shared an id and one was lost.
  Companion members now carry the companion's name in the id
  (`Order.Companion.create`, or `Shop.Factory.open` for a named companion), and
  calls such as `Order.empty()` still resolve. V2 spaces only.
- A field or property and a method with the same name in one class shared an
  id, so one was lost along with its source, calls, and description. The
  field now gets its kind as a suffix (`Foo.bar#variable`, `Foo.BAR#constant`)
  while the method keeps its id, and a bare call `bar()` resolves to the
  method. V2 spaces only.
- Summarization retry and batch-packing edge cases, including identical
  oversized prompts being re-sent.
- Git URL validation rejects URLs whose allowlisted host could differ from the
  host git connects to: a percent-encoded user name or host, or an authority
  that `urlparse` and git split differently (such as
  `ssh://git@github.com?@evil.example.net/...`). A malformed bracketed host now
  returns a validation error.
- OAuth `code` and `state` values no longer appear in traces or the DEBUG
  request log. FastAPI's built-in telemetry, which recorded the raw query
  string, is turned off.
- A space that failed during upload or deletion lost its owner and provenance
  in `status.json`. The failed status now keeps them, so the owner can still
  see the space and retry.

## [1.1.0] - 2026-11-27

### Added

- Human-friendly `display_name` labels for components in the UI and REST API,
  derived from the component id (parent-qualified, with file-hash and overload
  suffixes stripped). Not persisted and not exposed to the service, MCP tools, or
  the agent, so it stays a presentation-only concern.

### Changed

- Newly minted component ids use an angle-bracket path-hash prefix
  (`stem<digest>`). Existing ids keep their legacy form across a refresh, and V1
  spaces and full-index creation are unaffected.
- Component names are now derived from the id; the separately persisted `_name`
  field was removed. Overload discriminators use a `#` separator.
- `search_components` in the MCP layer strips the `space_id::` prefix before
  matching, so patterns match ids the same way the UI does.
- Third-party log level can be set independently of `CODEKB_LOG_LEVEL`.
- Authorization allow decisions log at DEBUG; denies stay at INFO.
- Upgraded `aws-opentelemetry-distro` to 0.24.0.
- Bumped frontend dependencies (vite, react-router, katex, mermaid).

### Fixed

- `display_name` now shows in Semantic Search and Global Search results.
- Stale component details are cleared when a new search starts.
- CDK deployment validation findings.
- `setup_aws.sh` IAM policy grants `GetIndex` on the index ARN and
  `kms:DescribeKey`.
- Local setup docs and the SPA route used by the e2e test.

## [1.0.0] - Initial baseline

First tracked release. Established the baseline feature set:

- Space Overviews: generated Markdown covering a codebase's business overview,
  application architecture, technology stack, and deployment architecture.
- Semantic code search over components by intent.
- Agent Hopper chat agent grounded in analyzed code, with an Impact Analysis mode.

[Unreleased]: https://github.com/awslabs/codekb/compare/v1.2.1...HEAD
[1.2.1]: https://github.com/awslabs/codekb/compare/v1.2.0...v1.2.1
[1.2.0]: https://github.com/awslabs/codekb/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/awslabs/codekb/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/awslabs/codekb/releases/tag/v1.0.0
