import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Table from "@cloudscape-design/components/table";
import type { SpaceTokenUsage } from "../../api/client";
import type { SpaceEstimate } from "../../api/estimates";
import { formatCost } from "../../estimateCost";
import {
  ModelCell,
  OperationCell,
  regionDisplay,
  OutputCell,
  SettingCell,
  UsagePart,
  totalsText,
  usageParts,
} from "../../components/TokenUsageColumns";
import { fmtWhen } from "./format";

interface TokenUsageRow extends UsagePart {
  id: string;
  operation: string;
  when?: string;
  detail?: string;
}

type TokenOp = "space_creation" | "space_overview" | "space_refresh";

const ALL_TOKEN_OPS: TokenOp[] = ["space_creation", "space_overview", "space_refresh"];

const TOKEN_OP_LABELS: Record<TokenOp, string> = {
  space_creation: "spaceDetail.tokenOp.space_creation",
  space_overview: "spaceDetail.tokenOp.space_overview",
  space_refresh: "spaceDetail.tokenOp.space_refresh",
};

/** Flatten persisted per-operation token usage into one row per event,
 * optionally limited to a subset of operations.
 *
 * Scales as the space accrues more operations: space creation is a single
 * row; Space Overview regenerations and (future) space refreshes contribute
 * one row each from their `recent` history. */
function buildTokenRows(
  t: TFunction,
  usage?: SpaceTokenUsage,
  operations: TokenOp[] = ALL_TOKEN_OPS,
): TokenUsageRow[] {
  const rows: TokenUsageRow[] = [];
  const include = (op: TokenOp) => operations.includes(op);

  const creation = usage?.space_creation;
  if (include("space_creation") && creation?.totals && creation.totals.total > 0) {
    // One row per workload (function descriptions, business vocabulary).
    usageParts(creation).forEach((part, i) => {
      rows.push({
        ...part,
        id: `creation-${i}`,
        operation: t(TOKEN_OP_LABELS.space_creation),
        when: creation.generated_at,
      });
    });
  }

  const pushRecent = (
    rec: SpaceTokenUsage["space_overview"],
    op: TokenOp,
    prefix: string,
  ) => {
    if (!include(op)) return;
    (rec?.recent ?? []).forEach((entry, i) => {
      // Show every run in the history, including zero-token ones (e.g. a
      // no-op space refresh that re-summarized nothing).
      usageParts(entry).forEach((part, j) => {
        rows.push({
          ...part,
          id: `${prefix}-${entry.at ?? i}-${j}`,
          operation: t(TOKEN_OP_LABELS[op]),
          when: entry.at,
          detail: entry.trigger,
        });
      });
    });
  };

  pushRecent(usage?.space_overview, "space_overview", "ov");
  pushRecent(usage?.space_refresh, "space_refresh", "rf");

  // Most recent first; undated rows sort last.
  return rows.sort((a, b) => (b.when ?? "").localeCompare(a.when ?? ""));
}

/** The pre-analysis estimate as a row, so it reads beside what the creation really used. */
function estimateRow(t: TFunction, { created_at, result }: SpaceEstimate): TokenUsageRow {
  const cost = formatCost(result);
  return {
    id: "estimate",
    operation: t("estimate.rowLabel"),
    detail: cost ?? undefined,
    when: created_at,
    models: [result.model_id],
    input: result.estimated_input_tokens,
    output: result.estimated_output_tokens,
    total: result.estimated_input_tokens + result.estimated_output_tokens,
    thinkingTokens: 0,
    noCalls: false,
  };
}

const RECURRING_TOKEN_OPS = ["space_overview", "space_refresh"] as const;

/** Tokens of every run. The rows list only each operation's newest runs. */
function lifetimeTokenTotals(
  usage?: SpaceTokenUsage,
  operations: TokenOp[] = ALL_TOKEN_OPS,
): { input: number; output: number; total: number; thinkingTokens: number } {
  const parts = [
    operations.includes("space_creation") ? usage?.space_creation?.totals : undefined,
    ...RECURRING_TOKEN_OPS.map((op) =>
      operations.includes(op) ? usage?.[op]?.cumulative?.totals : undefined,
    ),
  ];
  const sum = { input: 0, output: 0, total: 0, thinkingTokens: 0 };
  for (const t of parts) {
    sum.input += t?.input ?? 0;
    sum.output += t?.output ?? 0;
    sum.total += t?.total ?? 0;
    sum.thinkingTokens += t?.thinking ?? 0;
  }
  return sum;
}

/** True when an operation has run more times than its listed history. */
function hasUnlistedRuns(
  usage?: SpaceTokenUsage,
  operations: TokenOp[] = ALL_TOKEN_OPS,
): boolean {
  return RECURRING_TOKEN_OPS.some((op) => {
    const rec = usage?.[op];
    return operations.includes(op) && (rec?.generation_count ?? 0) > (rec?.recent?.length ?? 0);
  });
}

/** Dedicated, scalable view of Bedrock token consumption per operation. */
export function TokenConsumptionTable({
  usage,
  pricingUrl,
  model,
  operations,
  title,
  description,
  variant = "embedded",
  estimate,
}: {
  estimate?: SpaceEstimate | null;
  usage?: SpaceTokenUsage;
  pricingUrl?: string;
  model?: { model_id?: string; region?: string };
  operations?: TokenOp[];
  title?: string;
  description?: string;
  variant?: "container" | "embedded";
}) {
  const { t } = useTranslation();
  const rows = buildTokenRows(t, usage, operations);
  if (estimate) {
    // Above the creation rows, or first when the creation has recorded nothing yet.
    const creationAt = rows.findIndex((row) => row.id.startsWith("creation-"));
    rows.splice(Math.max(creationAt, 0), 0, estimateRow(t, estimate));
  }
  if (rows.length === 0) return null;
  const regions = regionDisplay(rows, model?.region);
  const grand = lifetimeTokenTotals(usage, operations);
  const olderRunsHidden = hasUnlistedRuns(usage, operations);

  return (
    <ExpandableSection
      variant="container"
      headerText={title ?? t("spaceDetail.tokenTitle")}
      headerCounter={`(${rows.length})`}
      headerDescription={description ?? t("spaceDetail.tokenDesc")}
    >
      <SpaceBetween size="s">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end", flexWrap: "wrap", gap: 8 }}>
          {/* The model is per row: each operation ran with its own, and the
              configured model can change between operations. */}
          {regions.header ? (
            <Box variant="small" color="text-body-secondary">
              {t("spaceDetail.region")} <Box variant="code" display="inline">{regions.header}</Box>
            </Box>
          ) : <span />}
          {pricingUrl && (
            <Button href={pricingUrl} target="_blank" iconAlign="right" iconName="external">
              {t("spaceDetail.bedrockPricing")}
            </Button>
          )}
        </div>
        <Table
          variant={variant}
          items={rows}
          columnDefinitions={[
            {
              id: "operation",
              header: t("spaceDetail.colOperation"),
              cell: (r) => (
                <OperationCell
                  label={r.detail ? `${r.operation} (${r.detail})` : r.operation}
                  workload={r.workload}
                />
              ),
            },
            { id: "when", header: t("spaceDetail.colWhen"), cell: (r) => fmtWhen(r.when) },
            {
              id: "model",
              header: t("spaceDetail.colModel"),
              cell: (r) => (
                <ModelCell
                  models={r.models}
                  noCalls={r.noCalls}
                  region={regions.perRow ? r.region : undefined}
                />
              ),
            },
            { id: "thinking", header: t("spaceDetail.colThinking"), cell: (r) => <SettingCell value={r.thinking} noCalls={r.noCalls} /> },
            { id: "effort", header: t("spaceDetail.colEffort"), cell: (r) => <SettingCell value={r.effort} noCalls={r.noCalls} /> },
            { id: "input", header: t("spaceDetail.colInput"), cell: (r) => r.input.toLocaleString() },
            {
              id: "output",
              header: t("spaceDetail.colOutput"),
              cell: (r) => <OutputCell output={r.output} thinkingTokens={r.thinkingTokens} />,
            },
            { id: "total", header: t("spaceDetail.colTotal"), cell: (r) => r.total.toLocaleString() },
          ]}
          footer={
            <SpaceBetween size="xxs">
              <Box textAlign="right" fontWeight="bold">
                {totalsText([grand])}
              </Box>
              {olderRunsHidden && (
                <Box textAlign="right" variant="small" color="text-body-secondary">
                  {t("spaceDetail.tokenOlderRuns")}
                </Box>
              )}
            </SpaceBetween>
          }
        />
      </SpaceBetween>
    </ExpandableSection>
  );
}
