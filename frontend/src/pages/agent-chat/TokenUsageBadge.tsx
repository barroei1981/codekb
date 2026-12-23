import { useTranslation } from "react-i18next";
import Badge from "@cloudscape-design/components/badge";
import Box from "@cloudscape-design/components/box";

export interface TokenUsageInfo {
  by_model?: Record<string, { input: number; output: number }>;
  totals?: { input: number; output: number; total: number };
  /** The part of the totals the provider did not report, for a stopped answer. */
  estimated?: { input: number; output: number };
}

/** Format a token count compactly (e.g. 12,480). */
function fmtTokens(n: number): string {
  return n.toLocaleString();
}

/** Small footer line showing Bedrock token consumption for a chat turn. */
export default function TokenUsageBadge({
  usage,
  pricingUrl,
}: {
  usage?: TokenUsageInfo;
  pricingUrl?: string;
}) {
  const { t } = useTranslation();
  const totals = usage?.totals;
  if (!totals || totals.total <= 0) return null;
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
      <Badge color="blue">{t("agentChat.tokensBadge", { total: fmtTokens(totals.total) })}</Badge>
      <Box variant="small" color="text-body-secondary">
        {t("agentChat.tokensInOut", { input: fmtTokens(totals.input), output: fmtTokens(totals.output) })}
        {pricingUrl && (
          <>
            {" · "}
            <a href={pricingUrl} target="_blank" rel="noopener noreferrer">
              {t("agentChat.estimateCost")}
            </a>
          </>
        )}
      </Box>
      {usage.estimated && (
        <Box variant="small" color="text-status-warning">
          {t("agentChat.tokensEstimated", {
            input: fmtTokens(usage.estimated.input),
            output: fmtTokens(usage.estimated.output),
          })}
        </Box>
      )}
    </div>
  );
}
