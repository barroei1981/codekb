/**
 * Optional backend settings taken from the deploy shell. Each set variable goes
 * to the container unchanged and the backend validates it at startup; an unset
 * one is omitted, so the backend's default applies.
 */

// Mirror backend/src/core/llm_settings.py (Workload and its env fields).
const LLM_WORKLOADS = ["SUMMARIZATION", "BUSINESS_CONTEXT", "OVERVIEW", "CHAT"];
const LLM_WORKLOAD_FIELDS = ["MODEL_ID", "MAX_TOKENS", "THINKING", "EFFORT"];

// Names mirror backend/src/core/config_env.py.
const PASSED_THROUGH_NAMES = [
  "CODEKB_LLM_THINKING",
  "CODEKB_LLM_EFFORT",
  "CODEKB_LLM_STARTUP_CHECK",
  ...LLM_WORKLOADS.flatMap((workload) =>
    LLM_WORKLOAD_FIELDS.map((field) => `CODEKB_${workload}_${field}`),
  ),
  "CODEKB_LLM_ALLOWED_MODELS",
  "CODEKB_LLM_GATEWAY_ENABLED",
  "CODEKB_LLM_GATEWAY_BASE_URL",
  "CODEKB_LLM_GATEWAY_API_KEY_ENV",
  "CODEKB_LLM_GATEWAY_API_KEY_HEADER",
  "CODEKB_LLM_GATEWAY_PROTOCOL",
  "CODEKB_AGENT_CUSTOM_INSTRUCTIONS",
  "CODEKB_AGENT_VOCABULARY",
  "CODEKB_ADMIN_SUBJECTS",
  "CODEKB_ADMIN_GROUPS",
  "CODEKB_AUDIT_QUERY_MAX_DAYS",
  "CODEKB_AUDIT_RETENTION_DAYS",
  "CODEKB_CHATS_ENABLED",
  "CODEKB_CHATS_MAX_BYTES",
  "CODEKB_CHATS_RETENTION_DAYS",
  "CODEKB_RETENTION_RUN_AT_UTC",
  "CODEKB_PROPOSALS_ENABLED",
  "CODEKB_ANALYSIS_LANGUAGE_PATH_PATTERNS",
  "CODEKB_ANALYSIS_RESUME_ENABLED",
  "CODEKB_REFRESH_RESUME_ENABLED",
  "CODEKB_DOCUMENT_INCLUDE_GLOBS",
  "CODEKB_DOCUMENT_SUMMARIZE",
  "CODEKB_INSIGHT_MAX_RESULTS",
  "CODEKB_INSIGHT_COVERAGE_MAX_DEPTH",
  "CODEKB_MAX_SYMLINKS",
  "CODEKB_ESTIMATE_TOKENS_PER_DESCRIPTION",
  "CODEKB_ESTIMATE_DESCRIPTIONS_PER_FUNCTION",
  "CODEKB_ESTIMATE_CHARS_PER_TOKEN",
  "CODEKB_ESTIMATE_PRICE_INPUT_USD_PER_MILLION",
  "CODEKB_ESTIMATE_PRICE_OUTPUT_USD_PER_MILLION",
  "CODEKB_ESTIMATE_SECONDS_PER_REQUEST",
  "CODEKB_ESTIMATE_TTL_HOURS",
  "CODEKB_LOCK_LEASE_SECONDS",
  "CODEKB_LOCK_RENEW_SECONDS",
  "CODEKB_LOCK_STOP_POLL_SECONDS",
  "CODEKB_SWEEPER_INTERVAL_SECONDS",
  "CODEKB_SCHEDULER_ENABLED",
  "CODEKB_SCHEDULER_TICK_SECONDS",
  "CODEKB_SCHEDULER_CATCH_UP_SECONDS",
  "CODEKB_SCHEDULER_SLOT_RETENTION_DAYS",
  "CODEKB_SHUTDOWN_DEADLINE_SECONDS",
  "CODEKB_WEBHOOK_MAX_BODY_BYTES",
  "CODEKB_WEBHOOK_SECRET_CACHE_SECONDS",
  "CODEKB_OAUTH_RELAY_TTL_SECONDS",
  "CODEKB_OAUTH_CIMD_ENABLED",
  "CODEKB_OAUTH_CIMD_TIMEOUT_SECONDS",
  "CODEKB_OAUTH_CIMD_MAX_BYTES",
  "CODEKB_OAUTH_CIMD_CACHE_SECONDS",
];

// The values the backend reads as true.
const TRUE_VALUES = ["1", "true", "yes", "on"];

export function settingsEnvironment(
  deployShell: NodeJS.ProcessEnv,
): Record<string, string> {
  return Object.fromEntries(
    PASSED_THROUGH_NAMES.flatMap((name) => {
      const value = deployShell[name];
      return value !== undefined && value !== "" ? [[name, value]] : [];
    }),
  );
}

export interface GatewayApiKeySecret {
  /** Container variable the backend reads the key from. */
  environmentName: string;
  /** Complete ARN of the Secrets Manager secret holding the key. */
  secretArn: string;
}

/**
 * The AI gateway key is a secret, so the deploy shell names the secret that
 * holds it and ECS injects the value; it never appears in the template.
 */
export function gatewayApiKeySecret(
  deployShell: NodeJS.ProcessEnv,
): GatewayApiKeySecret | undefined {
  const environmentName = deployShell.CODEKB_LLM_GATEWAY_API_KEY_ENV;
  const secretArn = deployShell.CODEKB_LLM_GATEWAY_API_KEY_SECRET_ARN;
  const gatewayEnabled = TRUE_VALUES.includes(
    (deployShell.CODEKB_LLM_GATEWAY_ENABLED ?? "").trim().toLowerCase(),
  );
  if (!gatewayEnabled && !environmentName && !secretArn) {
    return undefined;
  }
  if (!environmentName) {
    throw new Error(
      "The AI gateway needs CODEKB_LLM_GATEWAY_API_KEY_ENV, the name of the " +
        "container variable that receives the key.",
    );
  }
  // The given value is not echoed: it may be the key itself.
  if (
    !/^arn:[\w-]+:secretsmanager:[\w-]+:\d{12}:secret:.+$/.test(secretArn ?? "")
  ) {
    throw new Error(
      "The AI gateway needs CODEKB_LLM_GATEWAY_API_KEY_SECRET_ARN, the complete " +
        "ARN of the Secrets Manager secret that holds the key.",
    );
  }
  return { environmentName, secretArn: secretArn! };
}
