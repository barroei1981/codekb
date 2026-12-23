"""Environment variable to configuration key mapping used by ConfigurationManager."""

from typing import Dict

from .llm_settings import (
    defaults_env_overrides,
    workload_env_overrides,
    workload_int_env_vars,
)

# Mapping of environment variables to config dot-paths
ENV_OVERRIDES: Dict[str, str] = {
    "CODEKB_EXCLUDE_PATTERNS_EXTRA": "analysis.exclude_patterns",
    "CODEKB_DOCUMENT_INCLUDE_GLOBS": "analysis.documents.include_globs",
    "CODEKB_DOCUMENT_SUMMARIZE": "analysis.documents.summarize",
    "CODEKB_ANALYSIS_LANGUAGE_PATH_PATTERNS": "analysis.language_path_patterns",
    "CODEKB_ANALYSIS_RESUME_ENABLED": "analysis.resume.enabled",
    "CODEKB_REFRESH_RESUME_ENABLED": "refresh.resume.enabled",
    "CODEKB_PROPOSALS_ENABLED": "proposals.enabled",
    "CODEKB_INSIGHT_MAX_RESULTS": "insight.max_results",
    "CODEKB_INSIGHT_COVERAGE_MAX_DEPTH": "insight.coverage_max_depth",
    "CODEKB_MAX_SYMLINKS": "analysis.max_symlinks",
    "CODEKB_STORAGE_BACKEND": "storage.backend",
    "CODEKB_S3_BUCKET": "storage.s3.bucket_name",
    "CODEKB_S3_REGION": "storage.s3.region",
    "CODEKB_S3_READ_TIMEOUT": "storage.s3.read_timeout",
    "CODEKB_S3_VECTORS_BUCKET": "storage.s3_vectors.bucket_name",
    "CODEKB_S3_VECTORS_REGION": "storage.s3_vectors.region",
    "CODEKB_S3_VECTORS_INDEX": "storage.s3_vectors.index_name",
    "CODEKB_S3_VECTORS_DEFAULT_TOP_K": "storage.s3_vectors.default_top_k",
    "CODEKB_LOG_LEVEL": "logging.level",
    "CODEKB_THIRD_PARTY_LOG_LEVEL": "logging.third_party_level",
    "CODEKB_LOG_PAYLOAD_MAX": "logging.payload_max_chars",
    # LLM shared defaults. The model and max_tokens keep their original
    # CODEKB_BEDROCK_* names; the per-workload overrides are generated
    # below from llm_settings.Workload.
    "CODEKB_BEDROCK_MODEL_ID": "llm.defaults.model_id",
    "CODEKB_BEDROCK_MAX_TOKENS": "llm.defaults.max_tokens",
    **defaults_env_overrides(),
    **workload_env_overrides(),
    "CODEKB_LLM_STARTUP_CHECK": "llm.startup_check",
    "CODEKB_LLM_ALLOWED_MODELS": "llm.allowed_models",
    "CODEKB_AGENT_CUSTOM_INSTRUCTIONS": "agent.custom_instructions",
    "CODEKB_AGENT_VOCABULARY": "agent.vocabulary",
    # Legacy web chat extended thinking
    "CODEKB_BEDROCK_REASONING": "llm.workloads.chat.reasoning",
    "CODEKB_BEDROCK_REASONING_BUDGET_TOKENS": "llm.workloads.chat.reasoning_budget_tokens",
    # Bedrock connection
    "CODEKB_BEDROCK_REGION": "llm.providers.bedrock.region",
    "CODEKB_BEDROCK_READ_TIMEOUT": "llm.providers.bedrock.read_timeout",
    # Always-on secret/PII guardrail. id + version are provisioned by the
    # deploy (CDK/CLI); enabled defaults true in default.yaml.
    "CODEKB_BEDROCK_GUARDRAIL_ENABLED": "llm.providers.bedrock.guardrail.enabled",
    "CODEKB_BEDROCK_GUARDRAIL_ID": "llm.providers.bedrock.guardrail.id",
    "CODEKB_BEDROCK_GUARDRAIL_VERSION": "llm.providers.bedrock.guardrail.version",
    # Optional AI gateway for text generation
    "CODEKB_LLM_GATEWAY_ENABLED": "llm.gateway.enabled",
    "CODEKB_LLM_GATEWAY_BASE_URL": "llm.gateway.base_url",
    "CODEKB_LLM_GATEWAY_API_KEY_ENV": "llm.gateway.api_key_env",
    "CODEKB_LLM_GATEWAY_API_KEY_HEADER": "llm.gateway.api_key_header",
    "CODEKB_LLM_GATEWAY_PROTOCOL": "llm.gateway.protocol",
    "CODEKB_SUMMARIZATION_CONCURRENCY": "summarization.concurrency",
    "CODEKB_SUMMARIZATION_INPUT_TOKEN_BUDGET": "summarization.input_token_budget",
    "CODEKB_SUMMARIZATION_WARN_AFTER_STALE_S": "summarization.warn_after_stale_s",
    "CODEKB_SUMMARIZATION_FAIL_AFTER_STALE_S": "summarization.fail_after_stale_s",
    # Cognito auth
    "CODEKB_COGNITO_USER_POOL_ID": "authn.cognito.user_pool_id",
    "CODEKB_COGNITO_REGION": "authn.cognito.region",
    "CODEKB_COGNITO_DOMAIN_URL": "authn.cognito.domain_url",
    "CODEKB_COGNITO_MCP_CLIENT_ID": "authn.cognito.mcp_client_id",
    "CODEKB_COGNITO_APP_CLIENT_IDS": "authn.cognito.app_client_ids",
    "CODEKB_COGNITO_IDP_NAME": "authn.cognito.idp_name",
    "CODEKB_PUBLIC_DOMAIN": "authn.public_domain",
    # Security response headers
    "CODEKB_SECURITY_HEADERS_ENABLED": "security.headers.enabled",
    "CODEKB_SECURITY_CSP": "security.headers.content_security_policy",
    "CODEKB_SECURITY_CSP_REPORT_ONLY": "security.headers.csp_report_only",
    "CODEKB_SECURITY_HSTS": "security.headers.hsts",
    "CODEKB_TRUSTED_HOSTS": "security.trusted_hosts",
    # HTTP server
    "CODEKB_ROOT_PATH": "server.root_path",
    "CODEKB_BIND_HOST": "server.bind_host",
    "CODEKB_BIND_PORT": "server.bind_port",
    # Git hosts
    "CODEKB_ALLOWED_GIT_HOSTS": "git.allowed_hosts",
    # Feature flags
    "CODEKB_ZIP_UPLOAD_ENABLED": "features.zip_upload_enabled",
    "CODEKB_ALLOW_CREDENTIALS_IN_GIT_URL": "features.allow_credentials_in_git_url",
    "CODEKB_ALLOW_PRIVATE_GIT_ADDRESSES": "features.allow_private_git_addresses",
    "CODEKB_OVERVIEW_GENERATION_ENABLED": "features.overview_generation_enabled",
    "CODEKB_BUSINESS_RELEVANCE_ENABLED": "features.business_relevance_enabled",
    "CODEKB_AGENT_HOPPER_ENABLED": "features.agent_hopper_enabled",
    # Per-user git credentials
    "CODEKB_GIT_CREDENTIALS_KMS_KEY_ARN": "gitcreds.kms_key_arn",
    "CODEKB_GIT_CREDENTIALS_PROVIDERS": "gitcreds.providers",
    # Optional custom (self-hosted) host per provider, as a full http(s) URL
    # with an optional port (e.g. https://github.example.com:8443).
    "CODEKB_GITHUB_CUSTOM_HOST": "gitcreds.github_custom_host",
    "CODEKB_GITLAB_CUSTOM_HOST": "gitcreds.gitlab_custom_host",
    "CODEKB_BITBUCKET_CUSTOM_HOST": "gitcreds.bitbucket_custom_host",
    "CODEKB_AZURE_DEVOPS_CUSTOM_HOST": "gitcreds.azure_devops_custom_host",
    # Authentication requirement. CODEKB_REQUIRE_AUTHENTICATION is the canonical
    # name; CODEKB_REQUIRE_AUTH is a backward-compatible alias.
    "CODEKB_REQUIRE_AUTHENTICATION": "authn.require_authentication",
    "CODEKB_REQUIRE_AUTH": "authn.require_authentication",
    # Identity from a signed JWT set by the deployment's own proxy
    "CODEKB_AUTHN_MODE": "authn.mode",
    "CODEKB_AUTHN_PROXY_HEADER": "authn.proxy.header",
    "CODEKB_AUTHN_PROXY_JWKS_URL": "authn.proxy.jwks_url",
    "CODEKB_AUTHN_PROXY_ISSUER": "authn.proxy.issuer",
    "CODEKB_AUTHN_PROXY_AUDIENCE": "authn.proxy.audience",
    "CODEKB_AUTHN_PROXY_SUBJECT_CLAIM": "authn.proxy.subject_claim",
    "CODEKB_AUTHN_PROXY_EMAIL_CLAIM": "authn.proxy.email_claim",
    "CODEKB_AUTHN_PROXY_GROUPS_CLAIM": "authn.proxy.groups_claim",
    "CODEKB_AUTHN_PROXY_ALGORITHMS": "authn.proxy.algorithms",
    # MCP sign-in relay
    "CODEKB_OAUTH_RELAY_TTL_SECONDS": "oauth.relay_ttl_seconds",
    "CODEKB_OAUTH_CIMD_ENABLED": "oauth.cimd.enabled",
    "CODEKB_OAUTH_CIMD_TIMEOUT_SECONDS": "oauth.cimd.timeout_seconds",
    "CODEKB_OAUTH_CIMD_MAX_BYTES": "oauth.cimd.max_bytes",
    "CODEKB_OAUTH_CIMD_CACHE_SECONDS": "oauth.cimd.cache_seconds",
    # Space authorization
    "CODEKB_REQUIRE_AUTHORIZATION": "authz.require_authorization",
    "CODEKB_AUTHZ_REPO_CACHE_TTL_HOURS": "authz.repo_cache_ttl_hours",
    "CODEKB_AUTHZ_REPO_CACHE_MAXSIZE": "authz.repo_cache_maxsize",
    "CODEKB_ADMIN_SUBJECTS": "authz.admin_subjects",
    "CODEKB_ADMIN_GROUPS": "authz.admin_groups",
    "CODEKB_AUDIT_QUERY_MAX_DAYS": "audit.query_max_days",
    "CODEKB_CHATS_ENABLED": "chats.enabled",
    "CODEKB_CHATS_MAX_BYTES": "chats.max_bytes",
    "CODEKB_AUDIT_RETENTION_DAYS": "audit.retention_days",
    "CODEKB_CHATS_RETENTION_DAYS": "chats.retention_days",
    "CODEKB_RETENTION_RUN_AT_UTC": "retention.run_at_utc",
    # Service runtime
    "CODEKB_MAX_CACHED_SPACES": "service.max_cached_spaces",
    "CODEKB_PIPELINE_POOL_SIZE": "service.pipeline_pool_size",
    # Space lock
    "CODEKB_LOCK_LEASE_SECONDS": "coordination.lock.lease_seconds",
    "CODEKB_LOCK_RENEW_SECONDS": "coordination.lock.renew_seconds",
    "CODEKB_LOCK_STOP_POLL_SECONDS": "coordination.lock.stop_poll_seconds",
    "CODEKB_SWEEPER_INTERVAL_SECONDS": "coordination.sweeper.interval_seconds",
    "CODEKB_SCHEDULER_ENABLED": "coordination.scheduler.enabled",
    "CODEKB_SCHEDULER_TICK_SECONDS": "coordination.scheduler.tick_seconds",
    "CODEKB_SCHEDULER_CATCH_UP_SECONDS": "coordination.scheduler.catch_up_seconds",
    "CODEKB_SCHEDULER_SLOT_RETENTION_DAYS": "coordination.scheduler.slot_retention_days",
    "CODEKB_SHUTDOWN_DEADLINE_SECONDS": "coordination.shutdown.deadline_seconds",
    # Push webhooks
    "CODEKB_WEBHOOK_MAX_BODY_BYTES": "webhooks.max_body_bytes",
    "CODEKB_WEBHOOK_SECRET_CACHE_SECONDS": "webhooks.secret_cache_seconds",
    # Pre-analysis estimates
    "CODEKB_ESTIMATE_TOKENS_PER_DESCRIPTION": "estimates.tokens_per_description",
    "CODEKB_ESTIMATE_DESCRIPTIONS_PER_FUNCTION": "estimates.descriptions_per_function",
    "CODEKB_ESTIMATE_CHARS_PER_TOKEN": "estimates.chars_per_token",
    "CODEKB_ESTIMATE_PRICE_INPUT_USD_PER_MILLION": "estimates.price_input_usd_per_million",
    "CODEKB_ESTIMATE_PRICE_OUTPUT_USD_PER_MILLION": "estimates.price_output_usd_per_million",
    "CODEKB_ESTIMATE_SECONDS_PER_REQUEST": "estimates.seconds_per_request",
    "CODEKB_ESTIMATE_TTL_HOURS": "estimates.ttl_hours",
    # Local source cache. The root is deliberately not configurable — see
    # SOURCE_CACHE_ROOT in service/source_provider.py.
    "CODEKB_SOURCE_CACHE_MAX_SIZE_GB": "source_cache.max_size_gb",
    "CODEKB_SOURCE_CACHE_REFRESH_CHECK_TTL_HOURS": "source_cache.refresh_check_ttl_hours",
    # Observability — OpenTelemetry log export. Uses the STANDARD OTEL_* names
    # (not CODEKB_*) so the OTel SDK and other in-process OTel libraries (e.g.
    # Strands) read the same env vars this app reads via get_config. Generic
    # names are listed before their logs-specific variants so the logs-specific
    # one wins when both are set.
    "OTEL_LOGS_EXPORTER": "observability.logs.exporter",
    # Logs-specific only: the generic OTEL_EXPORTER_OTLP_ENDPOINT is a base
    # URL needing "/v1/logs" appended, which this app's explicit-endpoint
    # exporter would skip, silently POSTing to the base URL.
    "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT": "observability.logs.endpoint",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "observability.logs.protocol",
    "OTEL_EXPORTER_OTLP_LOGS_PROTOCOL": "observability.logs.protocol",
    "OTEL_EXPORTER_OTLP_HEADERS": "observability.logs.headers",
    "OTEL_EXPORTER_OTLP_LOGS_HEADERS": "observability.logs.headers",
    "OTEL_SERVICE_NAME": "observability.logs.service_name",
    "OTEL_RESOURCE_ATTRIBUTES": "observability.logs.resource_attributes",
    "OTEL_CLOUDWATCH_LOG_STREAM_ROTATION_MINUTES": "observability.logs.cloudwatch_stream_rotation_minutes",
}

# Environment variables whose values must be coerced to int
INT_ENV_VARS: set = {
    "CODEKB_BEDROCK_MAX_TOKENS",
    "CODEKB_BEDROCK_READ_TIMEOUT",
    "CODEKB_BEDROCK_REASONING_BUDGET_TOKENS",
    "CODEKB_LOG_PAYLOAD_MAX",
    "CODEKB_MAX_SYMLINKS",
    "CODEKB_INSIGHT_MAX_RESULTS",
    "CODEKB_INSIGHT_COVERAGE_MAX_DEPTH",
    "CODEKB_S3_READ_TIMEOUT",
    "CODEKB_S3_VECTORS_DEFAULT_TOP_K",
    "CODEKB_SUMMARIZATION_CONCURRENCY",
    "CODEKB_SUMMARIZATION_INPUT_TOKEN_BUDGET",
    "CODEKB_SUMMARIZATION_WARN_AFTER_STALE_S",
    "CODEKB_SUMMARIZATION_FAIL_AFTER_STALE_S",
    "CODEKB_MAX_CACHED_SPACES",
    "CODEKB_PIPELINE_POOL_SIZE",
    "CODEKB_CHATS_MAX_BYTES",
    "CODEKB_OAUTH_CIMD_TIMEOUT_SECONDS",
    "CODEKB_OAUTH_CIMD_MAX_BYTES",
    "CODEKB_OAUTH_CIMD_CACHE_SECONDS",
    "OTEL_CLOUDWATCH_LOG_STREAM_ROTATION_MINUTES",
    "CODEKB_AUTHZ_REPO_CACHE_TTL_HOURS",
    "CODEKB_AUTHZ_REPO_CACHE_MAXSIZE",
    "CODEKB_ESTIMATE_TOKENS_PER_DESCRIPTION",
    "CODEKB_ESTIMATE_TTL_HOURS",
    *workload_int_env_vars(),
}

# Int env vars whose invalid value is kept, not skipped, so startup
# validation (validate_llm_settings) fails on it. Skipping would make the
# workload silently inherit the shared value.
STRICT_INT_ENV_VARS: set = workload_int_env_vars()

# Environment variables where an empty value means "not set", so the
# setting inherits instead of becoming "". An env var can't express YAML
# null, and per-workload LLM settings rely on inheritance.
EMPTY_IS_UNSET_ENV_VARS: set = {
    "CODEKB_COGNITO_IDP_NAME",
    *defaults_env_overrides(),
    *workload_env_overrides(),
}

# Environment variables whose values must be coerced to float.
FLOAT_ENV_VARS: set = {
    "CODEKB_SOURCE_CACHE_MAX_SIZE_GB",
    "CODEKB_SOURCE_CACHE_REFRESH_CHECK_TTL_HOURS",
    "CODEKB_ESTIMATE_DESCRIPTIONS_PER_FUNCTION",
    "CODEKB_ESTIMATE_CHARS_PER_TOKEN",
    "CODEKB_ESTIMATE_PRICE_INPUT_USD_PER_MILLION",
    "CODEKB_ESTIMATE_PRICE_OUTPUT_USD_PER_MILLION",
    "CODEKB_ESTIMATE_SECONDS_PER_REQUEST",
}

# Environment variables whose values must be coerced to bool
# (accepts "1"/"true"/"yes"/"on" case-insensitively; anything else is False)
BOOL_ENV_VARS: set = {
    "CODEKB_LLM_STARTUP_CHECK",
    "CODEKB_BEDROCK_REASONING",
    "CODEKB_BEDROCK_GUARDRAIL_ENABLED",
    "CODEKB_LLM_GATEWAY_ENABLED",
    "CODEKB_SECURITY_HEADERS_ENABLED",
    "CODEKB_SECURITY_CSP_REPORT_ONLY",
    "CODEKB_ZIP_UPLOAD_ENABLED",
    "CODEKB_ALLOW_CREDENTIALS_IN_GIT_URL",
    "CODEKB_ALLOW_PRIVATE_GIT_ADDRESSES",
    "CODEKB_OVERVIEW_GENERATION_ENABLED",
    "CODEKB_BUSINESS_RELEVANCE_ENABLED",
    "CODEKB_AGENT_HOPPER_ENABLED",
    "CODEKB_REQUIRE_AUTHORIZATION",
    "CODEKB_ANALYSIS_RESUME_ENABLED",
    "CODEKB_REFRESH_RESUME_ENABLED",
    "CODEKB_PROPOSALS_ENABLED",
    "CODEKB_DOCUMENT_SUMMARIZE",
    "CODEKB_SCHEDULER_ENABLED",
    "CODEKB_OAUTH_CIMD_ENABLED",
    "CODEKB_CHATS_ENABLED",
}

# Environment variables that EXTEND a list-valued config key instead of
# replacing it. The comma/newline-separated entries are appended to the list
# already loaded from default.yaml, so the values shipped there are always
# kept and a deployment only names the extra entries it wants. Entries are
# stripped, empties dropped, duplicates ignored (first-seen order preserved).
LIST_EXTEND_ENV_VARS: set = {
    "CODEKB_EXCLUDE_PATTERNS_EXTRA",
    "CODEKB_DOCUMENT_INCLUDE_GLOBS",
    "CODEKB_LLM_ALLOWED_MODELS",
    "CODEKB_ADMIN_SUBJECTS",
    "CODEKB_ADMIN_GROUPS",
}
