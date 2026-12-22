import * as assert from "node:assert/strict";
import * as cdk from "aws-cdk-lib";
import { Match, Template } from "aws-cdk-lib/assertions";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as elbv2 from "aws-cdk-lib/aws-elasticloadbalancingv2";
import { EdgeStack } from "../src/stacks/edge-stack";

const WEBHOOK_PATH = "/api/webhooks/*";
const WEBHOOK_HEADERS = [
  "Content-Type",
  "User-Agent",
  "X-Hub-Signature-256",
  "X-GitHub-Event",
  "X-GitHub-Delivery",
  "X-Gitlab-Token",
  "X-Gitlab-Event",
  "X-Hub-Signature",
  "X-Event-Key",
  "X-Request-UUID",
];

function synthesizeEdgeTemplate(): Template {
  const app = new cdk.App();
  const env = { account: "123456789012", region: "us-east-1" };
  const network = new cdk.Stack(app, "Network", { env });
  const loadBalancer = new elbv2.ApplicationLoadBalancer(network, "Alb", {
    vpc: new ec2.Vpc(network, "Vpc"),
  });
  const edge = new EdgeStack(app, "Edge", {
    env,
    resourcePrefix: "codekb-test",
    loadBalancer,
  });
  return Template.fromStack(edge);
}

const template = synthesizeEdgeTemplate();
const policies = template.findResources("AWS::CloudFront::OriginRequestPolicy");
const distribution = Object.values(
  template.findResources("AWS::CloudFront::Distribution"),
)[0];
const behaviors: Record<string, unknown>[] =
  distribution.Properties.DistributionConfig.CacheBehaviors;

const webhookIndex = behaviors.findIndex(
  (behavior) => behavior.PathPattern === WEBHOOK_PATH,
);
assert.ok(webhookIndex >= 0, `no cache behavior for ${WEBHOOK_PATH}`);

const apiIndex = behaviors.findIndex(
  (behavior) => behavior.PathPattern === "/api/*",
);
assert.ok(
  webhookIndex < apiIndex,
  "the webhook behavior must precede /api/* so CloudFront matches it first",
);

const webhookBehavior = behaviors[webhookIndex];
assert.equal(webhookBehavior.ViewerProtocolPolicy, "https-only");
assert.deepEqual(webhookBehavior.AllowedMethods, [
  "GET",
  "HEAD",
  "OPTIONS",
  "PUT",
  "PATCH",
  "POST",
  "DELETE",
]);

template.hasResourceProperties("AWS::CloudFront::OriginRequestPolicy", {
  OriginRequestPolicyConfig: {
    Name: "codekb-test-webhook-orp",
    HeadersConfig: {
      HeaderBehavior: "whitelist",
      Headers: WEBHOOK_HEADERS,
    },
    QueryStringsConfig: { QueryStringBehavior: "none" },
    CookiesConfig: { CookieBehavior: "none" },
  },
});

const webhookPolicyId = Object.keys(policies).find(
  (logicalId) =>
    policies[logicalId].Properties.OriginRequestPolicyConfig.Name ===
    "codekb-test-webhook-orp",
);
assert.deepEqual(webhookBehavior.OriginRequestPolicyId, {
  Ref: webhookPolicyId,
});

for (const [logicalId, policy] of Object.entries(policies)) {
  const headers: string[] =
    policy.Properties.OriginRequestPolicyConfig.HeadersConfig.Headers ?? [];
  assert.ok(
    !headers.some((header) => header.toLowerCase() === "x-user-identity"),
    `${logicalId} forwards X-User-Identity`,
  );
}

template.hasResourceProperties("AWS::CloudFront::Distribution", {
  DistributionConfig: Match.objectLike({
    CacheBehaviors: Match.arrayWith([
      Match.objectLike({ PathPattern: "/api/*" }),
    ]),
  }),
});

console.log("webhook edge checks passed");
