import * as assert from "node:assert/strict";
import * as cdk from "aws-cdk-lib";
import { Template } from "aws-cdk-lib/assertions";
import { WafStack } from "../src/stacks/waf-stack";

const OVERSIZE_LABEL = "awswaf:managed:aws:core-rule-set:SizeRestrictions_Body";

const stack = new WafStack(new cdk.App(), "Waf", {
  env: { account: "123456789012", region: "us-east-1" },
  resourcePrefix: "codekb-test",
});
const webAcl = Object.values(
  Template.fromStack(stack).findResources("AWS::WAFv2::WebACL"),
)[0];
interface WafRule {
  Name: string;
  Priority: number;
  Action?: unknown;
  Statement: unknown;
}

const rules: WafRule[] = webAcl.Properties.Rules;

function ruleNamed(name: string): WafRule {
  const rule = rules.find((candidate) => candidate.Name === name);
  assert.ok(rule, `no WAF rule named ${name}`);
  return rule;
}

function at(value: unknown, ...path: (string | number)[]): unknown {
  return path.reduce<unknown>(
    (current, key) =>
      (current as Record<string | number, unknown> | undefined)?.[key],
    value,
  );
}

assert.deepEqual(
  at(
    ruleNamed("AWSManagedCommonRuleSet").Statement,
    "ManagedRuleGroupStatement",
    "RuleActionOverrides",
  ),
  [{ Name: "SizeRestrictions_BODY", ActionToUse: { Count: {} } }],
);
assert.equal(
  at(
    ruleNamed("AWSManagedKnownBadInputs").Statement,
    "ManagedRuleGroupStatement",
    "RuleActionOverrides",
  ),
  undefined,
  "only the Common rule set's body-size rule is overridden",
);

const oversize = ruleNamed("BlockOversizeBodyOutsideWebhooks");
assert.deepEqual(oversize.Action, { Block: {} });
const otherPriorities = rules
  .filter((rule) => rule !== oversize)
  .map((rule) => rule.Priority);
assert.ok(
  oversize.Priority > Math.max(...otherPriorities),
  "the label is only visible to rules that run after the group",
);

const conditions = ["AndStatement", "Statements"];
assert.equal(
  at(oversize.Statement, ...conditions, 0, "LabelMatchStatement", "Key"),
  OVERSIZE_LABEL,
);
assert.equal(
  at(
    oversize.Statement,
    ...conditions,
    1,
    "NotStatement",
    "Statement",
    "ByteMatchStatement",
    "SearchString",
  ),
  "/api/webhooks/",
  "only the webhook path escapes the body limit",
);

console.log("waf rules checks passed");
