import * as assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

const SETTINGS: Record<string, string> = {
  CODEKB_PROPOSALS_ENABLED: "true",
  CODEKB_ADMIN_SUBJECTS: "subject-1,subject-2",
  CODEKB_ADMIN_GROUPS: "auditors",
  CODEKB_AUDIT_QUERY_MAX_DAYS: "62",
  CODEKB_AUDIT_RETENTION_DAYS: "30",
  CODEKB_CHATS_ENABLED: "false",
  CODEKB_CHATS_MAX_BYTES: "2048",
  CODEKB_CHATS_RETENTION_DAYS: "7",
  CODEKB_RETENTION_RUN_AT_UTC: "04:00",
  CODEKB_LLM_ALLOWED_MODELS: "us.anthropic.claude-a,us.anthropic.claude-b",
  CODEKB_AGENT_CUSTOM_INSTRUCTIONS: "Answer briefly.\nUse British English.",
  CODEKB_AGENT_VOCABULARY: "PSP: payment service provider",
  CODEKB_LLM_GATEWAY_ENABLED: "true",
  CODEKB_LLM_GATEWAY_BASE_URL: "https://gateway.example.com",
  CODEKB_LLM_GATEWAY_API_KEY_ENV: "GATEWAY_API_KEY",
  CODEKB_LLM_GATEWAY_API_KEY_HEADER: "x-gateway-key",
  CODEKB_LLM_GATEWAY_PROTOCOL: "bedrock_compatible",
  CODEKB_ANALYSIS_LANGUAGE_PATH_PATTERNS:
    '[{"pattern":"cbl/**","language":"cobol"}]',
  CODEKB_ANALYSIS_RESUME_ENABLED: "false",
  CODEKB_REFRESH_RESUME_ENABLED: "false",
  CODEKB_DOCUMENT_INCLUDE_GLOBS: "handbook/**/*.md",
  CODEKB_DOCUMENT_SUMMARIZE: "false",
  CODEKB_INSIGHT_MAX_RESULTS: "100",
  CODEKB_INSIGHT_COVERAGE_MAX_DEPTH: "5",
  CODEKB_MAX_SYMLINKS: "50",
  CODEKB_ESTIMATE_TOKENS_PER_DESCRIPTION: "200",
  CODEKB_ESTIMATE_DESCRIPTIONS_PER_FUNCTION: "1.5",
  CODEKB_ESTIMATE_CHARS_PER_TOKEN: "4",
  CODEKB_ESTIMATE_PRICE_INPUT_USD_PER_MILLION: "5",
  CODEKB_ESTIMATE_PRICE_OUTPUT_USD_PER_MILLION: "25",
  CODEKB_ESTIMATE_SECONDS_PER_REQUEST: "3",
  CODEKB_ESTIMATE_TTL_HOURS: "12",
  CODEKB_LOCK_LEASE_SECONDS: "240",
  CODEKB_LOCK_RENEW_SECONDS: "60",
  CODEKB_LOCK_STOP_POLL_SECONDS: "10",
  CODEKB_SWEEPER_INTERVAL_SECONDS: "90",
  CODEKB_SCHEDULER_ENABLED: "false",
  CODEKB_SCHEDULER_TICK_SECONDS: "120",
  CODEKB_SCHEDULER_CATCH_UP_SECONDS: "600",
  CODEKB_SCHEDULER_SLOT_RETENTION_DAYS: "14",
  CODEKB_SHUTDOWN_DEADLINE_SECONDS: "15",
  CODEKB_WEBHOOK_MAX_BODY_BYTES: "2097152",
  CODEKB_WEBHOOK_SECRET_CACHE_SECONDS: "60",
  CODEKB_OAUTH_RELAY_TTL_SECONDS: "300",
  CODEKB_OAUTH_CIMD_ENABLED: "false",
  CODEKB_OAUTH_CIMD_TIMEOUT_SECONDS: "3",
  CODEKB_OAUTH_CIMD_MAX_BYTES: "1024",
  CODEKB_OAUTH_CIMD_CACHE_SECONDS: "30",
};

const SECRET_ARN_VARIABLE = "CODEKB_LLM_GATEWAY_API_KEY_SECRET_ARN";
const SECRET_ARN =
  "arn:aws:secretsmanager:us-east-1:123456789012:secret:gateway-key-AbCdEf";

interface Container {
  Environment: { Name: string; Value: unknown }[];
  Secrets?: { Name: string; ValueFrom: unknown }[];
}

/** Runs the CDK app as scripts/deploy.sh does, with only the given settings. */
function synthesize(deployShell: Record<string, string>) {
  const outputDirectory = fs.mkdtempSync(
    path.join(os.tmpdir(), "codekb-settings-"),
  );
  try {
    const run = spawnSync(
      process.execPath,
      [path.join(__dirname, "..", "src", "main.js")],
      {
        env: {
          PATH: process.env.PATH,
          CODEKB_STAGE: "dev",
          CDK_DEFAULT_ACCOUNT: "123456789012",
          CDK_DEFAULT_REGION: "us-east-1",
          CDK_OUTDIR: outputDirectory,
          CDK_CONTEXT_JSON: '{"aws:cdk:disable-asset-staging":true}',
          ...deployShell,
        },
        encoding: "utf8",
      },
    );
    if (run.status !== 0) {
      return { error: run.stderr, container: undefined };
    }
    const template = JSON.parse(
      fs.readFileSync(
        path.join(outputDirectory, "codekb-dev-service.template.json"),
        "utf8",
      ),
    );
    const taskDefinition = Object.values<any>(template.Resources).find(
      (resource) => resource.Type === "AWS::ECS::TaskDefinition",
    );
    const container: Container =
      taskDefinition.Properties.ContainerDefinitions[0];
    return { error: undefined, container };
  } finally {
    fs.rmSync(outputDirectory, { recursive: true, force: true });
  }
}

function environmentOf(container: Container): Map<string, unknown> {
  return new Map(
    container.Environment.map((entry) => [entry.Name, entry.Value]),
  );
}

const { error: unsetError, container: unsetContainer } = synthesize({});
assert.equal(unsetError, undefined);
const unset = unsetContainer!;
for (const name of [...Object.keys(SETTINGS), SECRET_ARN_VARIABLE]) {
  assert.ok(
    !environmentOf(unset).has(name),
    `${name} is set although the deploy shell does not set it`,
  );
}
assert.equal(unset.Secrets, undefined);

const configured = synthesize({
  ...SETTINGS,
  [SECRET_ARN_VARIABLE]: SECRET_ARN,
}).container!;
const environment = environmentOf(configured);
for (const [name, value] of Object.entries(SETTINGS)) {
  assert.equal(environment.get(name), value, `${name} did not reach the task`);
}
assert.deepEqual(configured.Secrets, [
  { Name: "GATEWAY_API_KEY", ValueFrom: SECRET_ARN },
]);
assert.ok(!environment.has("GATEWAY_API_KEY"));
assert.ok(!environment.has(SECRET_ARN_VARIABLE));

const PLAIN_KEY = "sk-plain-key-value";
for (const [deployShell, expected] of [
  [{ CODEKB_LLM_GATEWAY_ENABLED: "true" }, "CODEKB_LLM_GATEWAY_API_KEY_ENV"],
  [{ [SECRET_ARN_VARIABLE]: SECRET_ARN }, "CODEKB_LLM_GATEWAY_API_KEY_ENV"],
  [{ CODEKB_LLM_GATEWAY_API_KEY_ENV: "GATEWAY_API_KEY" }, SECRET_ARN_VARIABLE],
  [
    {
      CODEKB_LLM_GATEWAY_API_KEY_ENV: "GATEWAY_API_KEY",
      [SECRET_ARN_VARIABLE]: PLAIN_KEY,
    },
    SECRET_ARN_VARIABLE,
  ],
] as [Record<string, string>, string][]) {
  const { error = "" } = synthesize(deployShell);
  assert.ok(error.includes(expected), `expected a refusal naming ${expected}`);
  assert.ok(!error.includes(PLAIN_KEY), "the refusal echoes the given value");
}

console.log("settings environment checks passed");
