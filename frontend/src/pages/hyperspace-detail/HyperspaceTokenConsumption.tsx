import { useTranslation } from "react-i18next";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Table from "@cloudscape-design/components/table";
import { RecurringTokenUsage } from "../../api/client";
import {
  ModelCell,
  OutputCell,
  regionDisplay,
  SettingCell,
  totalsText,
  usageParts,
} from "../../components/TokenUsageColumns";
import { fmtWhenUtc } from "./format";

/** Token consumption for the hyperspace SYNTHESIS only.
 *
 * Deliberately excludes member Space Overview (re)generation, which is billed
 * on each member space and shown there — summing it here would double-count.
 * The info banner makes that scope explicit so the (small) synthesis number
 * isn't mistaken for the full cost of the action.
 */
export default function HyperspaceTokenConsumption({
  usage,
  pricingUrl,
  model,
  memberCount,
}: {
  usage?: RecurringTokenUsage;
  pricingUrl?: string;
  model?: { model_id?: string; region?: string };
  memberCount: number;
}) {
  const { t } = useTranslation();
  const rows = (usage?.recent ?? [])
    .flatMap((entry, i) =>
      usageParts(entry).map((part, j) => ({
        ...part,
        id: `hov-${entry.at ?? i}-${j}`,
        when: entry.at,
        detail: entry.trigger,
      })),
    )
    .sort((a, b) => (b.when ?? "").localeCompare(a.when ?? ""));

  if (rows.length === 0) return null;
  const regions = regionDisplay(rows, model?.region);

  return (
    <ExpandableSection
      variant="container"
      headerText={t("hyperspaceDetail.tokenHeader")}
      headerCounter={`(${rows.length})`}
      headerDescription={t("hyperspaceDetail.tokenDescription")}
    >
      <SpaceBetween size="s">
        <Alert type="info">
          {t("hyperspaceDetail.tokenInfo", { count: memberCount })}
        </Alert>
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "flex-end",
            flexWrap: "wrap",
            gap: 8,
          }}
        >
          {/* The model is per row: the configured model can change between runs. */}
          {regions.header ? (
            <Box variant="small" color="text-body-secondary">
              {t("hyperspaceDetail.region")}{" "}
              <Box variant="code" display="inline">
                {regions.header}
              </Box>
            </Box>
          ) : (
            <span />
          )}
          {pricingUrl && (
            <Button href={pricingUrl} target="_blank" iconAlign="right" iconName="external">
              {t("hyperspaceDetail.bedrockPricing")}
            </Button>
          )}
        </div>
        <Table
          variant="embedded"
          items={rows}
          columnDefinitions={[
            {
              id: "operation",
              header: t("hyperspaceDetail.colOperation"),
              cell: (r) => (r.detail ? t("hyperspaceDetail.operationWithDetail", { detail: r.detail }) : t("hyperspaceDetail.operation")),
            },
            { id: "when", header: t("hyperspaceDetail.colWhen"), cell: (r) => fmtWhenUtc(r.when) },
            {
              id: "model",
              header: t("hyperspaceDetail.colModel"),
              cell: (r) => (
                <ModelCell
                  models={r.models}
                  noCalls={r.noCalls}
                  region={regions.perRow ? r.region : undefined}
                />
              ),
            },
            { id: "thinking", header: t("hyperspaceDetail.colThinking"), cell: (r) => <SettingCell value={r.thinking} noCalls={r.noCalls} /> },
            { id: "effort", header: t("hyperspaceDetail.colEffort"), cell: (r) => <SettingCell value={r.effort} noCalls={r.noCalls} /> },
            { id: "input", header: t("hyperspaceDetail.colInput"), cell: (r) => r.input.toLocaleString() },
            {
              id: "output",
              header: t("hyperspaceDetail.colOutput"),
              cell: (r) => <OutputCell output={r.output} thinkingTokens={r.thinkingTokens} />,
            },
            { id: "total", header: t("hyperspaceDetail.colTotal"), cell: (r) => r.total.toLocaleString() },
          ]}
          footer={
            <Box textAlign="right" fontWeight="bold">
              {totalsText(rows)}
            </Box>
          }
        />
      </SpaceBetween>
    </ExpandableSection>
  );
}
