"""The environment mapping tables moved to core/config_env.py unchanged.

The expected values below were taken from ConfigurationManager before the move.
"""

import pytest

from src.core import config_env
from src.core.config import ConfigurationManager

EXPECTED_ENV_OVERRIDES = {
    "CODEKB_EXCLUDE_PATTERNS_EXTRA": "analysis.exclude_patterns",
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
    "CODEKB_BEDROCK_MODEL_ID": "llm.defaults.model_id",
    "CODEKB_BEDROCK_MAX_TOKENS": "llm.defaults.max_tokens",
    "CODEKB_LLM_THINKING": "llm.defaults.thinking",
    "CODEKB_LLM_EFFORT": "llm.defaults.effort",
    "CODEKB_SUMMARIZATION_MODEL_ID": "llm.workloads.summarization.model_id",
    "CODEKB_SUMMARIZATION_MAX_TOKENS": "llm.workloads.summarization.max_tokens",
    "CODEKB_SUMMARIZATION_THINKING": "llm.workloads.summarization.thinking",
    "CODEKB_SUMMARIZATION_EFFORT": "llm.workloads.summarization.effort",
    "CODEKB_BUSINESS_CONTEXT_MODEL_ID": "llm.workloads.business_context.model_id",
    "CODEKB_BUSINESS_CONTEXT_MAX_TOKENS": "llm.workloads.business_context.max_tokens",
    "CODEKB_BUSINESS_CONTEXT_THINKING": "llm.workloads.business_context.thinking",
    "CODEKB_BUSINESS_CONTEXT_EFFORT": "llm.workloads.business_context.effort",
    "CODEKB_OVERVIEW_MODEL_ID": "llm.workloads.overview.model_id",
    "CODEKB_OVERVIEW_MAX_TOKENS": "llm.workloads.overview.max_tokens",
    "CODEKB_OVERVIEW_THINKING": "llm.workloads.overview.thinking",
    "CODEKB_OVERVIEW_EFFORT": "llm.workloads.overview.effort",
    "CODEKB_CHAT_MODEL_ID": "llm.workloads.chat.model_id",
    "CODEKB_CHAT_MAX_TOKENS": "llm.workloads.chat.max_tokens",
    "CODEKB_CHAT_THINKING": "llm.workloads.chat.thinking",
    "CODEKB_CHAT_EFFORT": "llm.workloads.chat.effort",
    "CODEKB_LLM_STARTUP_CHECK": "llm.startup_check",
    "CODEKB_BEDROCK_REASONING": "llm.workloads.chat.reasoning",
    "CODEKB_BEDROCK_REASONING_BUDGET_TOKENS": "llm.workloads.chat.reasoning_budget_tokens",
    "CODEKB_BEDROCK_REGION": "llm.providers.bedrock.region",
    "CODEKB_BEDROCK_READ_TIMEOUT": "llm.providers.bedrock.read_timeout",
    "CODEKB_BEDROCK_GUARDRAIL_ENABLED": "llm.providers.bedrock.guardrail.enabled",
    "CODEKB_BEDROCK_GUARDRAIL_ID": "llm.providers.bedrock.guardrail.id",
    "CODEKB_BEDROCK_GUARDRAIL_VERSION": "llm.providers.bedrock.guardrail.version",
    "CODEKB_SUMMARIZATION_CONCURRENCY": "summarization.concurrency",
    "CODEKB_SUMMARIZATION_INPUT_TOKEN_BUDGET": "summarization.input_token_budget",
    "CODEKB_SUMMARIZATION_WARN_AFTER_STALE_S": "summarization.warn_after_stale_s",
    "CODEKB_SUMMARIZATION_FAIL_AFTER_STALE_S": "summarization.fail_after_stale_s",
    "CODEKB_COGNITO_USER_POOL_ID": "authn.cognito.user_pool_id",
    "CODEKB_COGNITO_REGION": "authn.cognito.region",
    "CODEKB_COGNITO_DOMAIN_URL": "authn.cognito.domain_url",
    "CODEKB_COGNITO_MCP_CLIENT_ID": "authn.cognito.mcp_client_id",
    "CODEKB_SECURITY_HEADERS_ENABLED": "security.headers.enabled",
    "CODEKB_SECURITY_CSP": "security.headers.content_security_policy",
    "CODEKB_SECURITY_CSP_REPORT_ONLY": "security.headers.csp_report_only",
    "CODEKB_SECURITY_HSTS": "security.headers.hsts",
    "CODEKB_ZIP_UPLOAD_ENABLED": "features.zip_upload_enabled",
    "CODEKB_ALLOW_CREDENTIALS_IN_GIT_URL": "features.allow_credentials_in_git_url",
    "CODEKB_ALLOW_PRIVATE_GIT_ADDRESSES": "features.allow_private_git_addresses",
    "CODEKB_OVERVIEW_GENERATION_ENABLED": "features.overview_generation_enabled",
    "CODEKB_BUSINESS_RELEVANCE_ENABLED": "features.business_relevance_enabled",
    "CODEKB_AGENT_HOPPER_ENABLED": "features.agent_hopper_enabled",
    "CODEKB_GIT_CREDENTIALS_KMS_KEY_ARN": "gitcreds.kms_key_arn",
    "CODEKB_GIT_CREDENTIALS_PROVIDERS": "gitcreds.providers",
    "CODEKB_GITHUB_CUSTOM_HOST": "gitcreds.github_custom_host",
    "CODEKB_GITLAB_CUSTOM_HOST": "gitcreds.gitlab_custom_host",
    "CODEKB_BITBUCKET_CUSTOM_HOST": "gitcreds.bitbucket_custom_host",
    "CODEKB_REQUIRE_AUTHENTICATION": "authn.require_authentication",
    "CODEKB_REQUIRE_AUTH": "authn.require_authentication",
    "CODEKB_REQUIRE_AUTHORIZATION": "authz.require_authorization",
    "CODEKB_AUTHZ_REPO_CACHE_TTL_HOURS": "authz.repo_cache_ttl_hours",
    "CODEKB_AUTHZ_REPO_CACHE_MAXSIZE": "authz.repo_cache_maxsize",
    "CODEKB_MAX_CACHED_SPACES": "service.max_cached_spaces",
    "CODEKB_PIPELINE_POOL_SIZE": "service.pipeline_pool_size",
    "CODEKB_SOURCE_CACHE_MAX_SIZE_GB": "source_cache.max_size_gb",
    "CODEKB_SOURCE_CACHE_REFRESH_CHECK_TTL_HOURS": "source_cache.refresh_check_ttl_hours",
    "OTEL_LOGS_EXPORTER": "observability.logs.exporter",
    "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT": "observability.logs.endpoint",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "observability.logs.protocol",
    "OTEL_EXPORTER_OTLP_LOGS_PROTOCOL": "observability.logs.protocol",
    "OTEL_EXPORTER_OTLP_HEADERS": "observability.logs.headers",
    "OTEL_EXPORTER_OTLP_LOGS_HEADERS": "observability.logs.headers",
    "OTEL_SERVICE_NAME": "observability.logs.service_name",
    "OTEL_RESOURCE_ATTRIBUTES": "observability.logs.resource_attributes",
    "OTEL_CLOUDWATCH_LOG_STREAM_ROTATION_MINUTES": "observability.logs.cloudwatch_stream_rotation_minutes",
}

EXPECTED_ENV_SETS = {
    "_INT_ENV_VARS": {
        "CODEKB_AUTHZ_REPO_CACHE_MAXSIZE",
        "CODEKB_AUTHZ_REPO_CACHE_TTL_HOURS",
        "CODEKB_BEDROCK_MAX_TOKENS",
        "CODEKB_BEDROCK_READ_TIMEOUT",
        "CODEKB_BEDROCK_REASONING_BUDGET_TOKENS",
        "CODEKB_BUSINESS_CONTEXT_MAX_TOKENS",
        "CODEKB_CHAT_MAX_TOKENS",
        "CODEKB_LOG_PAYLOAD_MAX",
        "CODEKB_MAX_CACHED_SPACES",
        "CODEKB_OVERVIEW_MAX_TOKENS",
        "CODEKB_PIPELINE_POOL_SIZE",
        "CODEKB_S3_READ_TIMEOUT",
        "CODEKB_S3_VECTORS_DEFAULT_TOP_K",
        "CODEKB_SUMMARIZATION_CONCURRENCY",
        "CODEKB_SUMMARIZATION_FAIL_AFTER_STALE_S",
        "CODEKB_SUMMARIZATION_INPUT_TOKEN_BUDGET",
        "CODEKB_SUMMARIZATION_MAX_TOKENS",
        "CODEKB_SUMMARIZATION_WARN_AFTER_STALE_S",
        "OTEL_CLOUDWATCH_LOG_STREAM_ROTATION_MINUTES",
    },
    "_STRICT_INT_ENV_VARS": {
        "CODEKB_BUSINESS_CONTEXT_MAX_TOKENS",
        "CODEKB_CHAT_MAX_TOKENS",
        "CODEKB_OVERVIEW_MAX_TOKENS",
        "CODEKB_SUMMARIZATION_MAX_TOKENS",
    },
    "_EMPTY_IS_UNSET_ENV_VARS": {
        "CODEKB_BUSINESS_CONTEXT_EFFORT",
        "CODEKB_BUSINESS_CONTEXT_MAX_TOKENS",
        "CODEKB_BUSINESS_CONTEXT_MODEL_ID",
        "CODEKB_BUSINESS_CONTEXT_THINKING",
        "CODEKB_CHAT_EFFORT",
        "CODEKB_CHAT_MAX_TOKENS",
        "CODEKB_CHAT_MODEL_ID",
        "CODEKB_CHAT_THINKING",
        "CODEKB_LLM_EFFORT",
        "CODEKB_LLM_THINKING",
        "CODEKB_OVERVIEW_EFFORT",
        "CODEKB_OVERVIEW_MAX_TOKENS",
        "CODEKB_OVERVIEW_MODEL_ID",
        "CODEKB_OVERVIEW_THINKING",
        "CODEKB_SUMMARIZATION_EFFORT",
        "CODEKB_SUMMARIZATION_MAX_TOKENS",
        "CODEKB_SUMMARIZATION_MODEL_ID",
        "CODEKB_SUMMARIZATION_THINKING",
    },
    "_FLOAT_ENV_VARS": {
        "CODEKB_SOURCE_CACHE_MAX_SIZE_GB",
        "CODEKB_SOURCE_CACHE_REFRESH_CHECK_TTL_HOURS",
    },
    "_BOOL_ENV_VARS": {
        "CODEKB_AGENT_HOPPER_ENABLED",
        "CODEKB_ALLOW_CREDENTIALS_IN_GIT_URL",
        "CODEKB_ALLOW_PRIVATE_GIT_ADDRESSES",
        "CODEKB_BEDROCK_GUARDRAIL_ENABLED",
        "CODEKB_BEDROCK_REASONING",
        "CODEKB_BUSINESS_RELEVANCE_ENABLED",
        "CODEKB_LLM_STARTUP_CHECK",
        "CODEKB_OVERVIEW_GENERATION_ENABLED",
        "CODEKB_REQUIRE_AUTHORIZATION",
        "CODEKB_SECURITY_CSP_REPORT_ONLY",
        "CODEKB_SECURITY_HEADERS_ENABLED",
        "CODEKB_ZIP_UPLOAD_ENABLED",
    },
    "_LIST_EXTEND_ENV_VARS": {
        "CODEKB_EXCLUDE_PATTERNS_EXTRA",
    },
}

TABLE_NAMES = {
    "_ENV_OVERRIDES": "ENV_OVERRIDES",
    "_INT_ENV_VARS": "INT_ENV_VARS",
    "_STRICT_INT_ENV_VARS": "STRICT_INT_ENV_VARS",
    "_EMPTY_IS_UNSET_ENV_VARS": "EMPTY_IS_UNSET_ENV_VARS",
    "_FLOAT_ENV_VARS": "FLOAT_ENV_VARS",
    "_BOOL_ENV_VARS": "BOOL_ENV_VARS",
    "_LIST_EXTEND_ENV_VARS": "LIST_EXTEND_ENV_VARS",
}


def test_env_overrides_keep_every_original_entry():
    assert EXPECTED_ENV_OVERRIDES.items() <= ConfigurationManager._ENV_OVERRIDES.items()


@pytest.mark.parametrize("attribute", sorted(EXPECTED_ENV_SETS))
def test_env_variable_sets_keep_every_original_entry(attribute):
    assert EXPECTED_ENV_SETS[attribute] <= getattr(ConfigurationManager, attribute)


@pytest.mark.parametrize("attribute, table", sorted(TABLE_NAMES.items()))
def test_class_attributes_alias_the_module_tables(attribute, table):
    assert getattr(ConfigurationManager, attribute) is getattr(config_env, table)
