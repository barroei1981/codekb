import { useTranslation } from "react-i18next";
import Badge from "@cloudscape-design/components/badge";
import Box from "@cloudscape-design/components/box";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import type { AnalysisStatus } from "../../api/client";
import { StatBox } from "./StatBox";

export function BusinessContextPanel({
  context,
  statistics,
  omitLowBusinessRelevance,
}: {
  context: NonNullable<AnalysisStatus["business_context"]>;
  statistics?: Record<string, any>;
  omitLowBusinessRelevance?: boolean;
}) {
  const { t } = useTranslation();
  const businessTerms = context.business_terms ?? [];
  const technicalTerms = context.technical_terms ?? [];
  const businessModules = context.business_modules ?? [];
  const entrypointPatterns = context.entrypoint_patterns ?? [];
  const totalTerms = businessTerms.length + technicalTerms.length + businessModules.length + entrypointPatterns.length;
  const tierCounts = relevanceTierCounts(statistics);

  return (
    <ExpandableSection
      variant="container"
      defaultExpanded={false}
      headerText={t("spaceDetail.bcHeader")}
      headerDescription={`${t("spaceDetail.bcDesc", { count: totalTerms, source: context.source ?? t("spaceDetail.unknown") })}${context.confidence != null ? ` · ${t("spaceDetail.bcConfidence", { percent: Math.round(context.confidence * 100) })}` : ""}`}
    >
      <SpaceBetween size="m">
        {context.error && (
          <StatusIndicator type="warning">{t("spaceDetail.fallbackUsed", { error: context.error })}</StatusIndicator>
        )}
        {tierCounts.total > 0 && (
          <BusinessRelevanceTierCounts
            counts={tierCounts}
            omitLowBusinessRelevance={omitLowBusinessRelevance}
          />
        )}
        <ColumnLayout columns={2} variant="text-grid">
          <TermGroup title={t("spaceDetail.businessTerms")} terms={businessTerms} />
          <TermGroup title={t("spaceDetail.technicalTerms")} terms={technicalTerms} />
          <TermGroup title={t("spaceDetail.businessModules")} terms={businessModules} />
          <TermGroup title={t("spaceDetail.entrypointPatterns")} terms={entrypointPatterns} />
        </ColumnLayout>
      </SpaceBetween>
    </ExpandableSection>
  );
}

function BusinessRelevanceTierCounts({
  counts,
  omitLowBusinessRelevance,
}: {
  counts: RelevanceTierCounts;
  omitLowBusinessRelevance?: boolean;
}) {
  const { t } = useTranslation();
  const considered = omitLowBusinessRelevance
    ? counts.high + counts.medium + counts.heuristic
    : counts.total;

  return (
    <SpaceBetween size="s">
      <Box color="text-body-secondary">
        {t("spaceDetail.tierConsidered", { considered, total: counts.total })}
        {omitLowBusinessRelevance ? ` · ${t("spaceDetail.tierLowOmitted")}` : ""}
      </Box>
      <ColumnLayout columns={4} variant="text-grid">
        <StatBox label={t("spaceDetail.tierHigh")} value={counts.high} detail={t("spaceDetail.scoreHigh")} />
        <StatBox label={t("spaceDetail.tierMedium")} value={counts.medium} detail={t("spaceDetail.scoreMedium")} />
        <StatBox label={t("spaceDetail.tierHeuristic")} value={counts.heuristic} detail={t("spaceDetail.scoreHeuristic")} />
        <StatBox label={t("spaceDetail.tierLow")} value={counts.low} detail={t("spaceDetail.scoreLow")} />
      </ColumnLayout>
    </SpaceBetween>
  );
}

type RelevanceTierCounts = {
  high: number;
  medium: number;
  heuristic: number;
  low: number;
  total: number;
};

function relevanceTierCounts(statistics?: Record<string, any>): RelevanceTierCounts {
  const raw =
    statistics?.business_relevance_function_method_tiers ??
    statistics?.business_relevance_tiers;
  const counts = raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};
  const high = numericCount(counts.high);
  const medium = numericCount(counts.medium);
  const heuristic = numericCount(counts.heuristic);
  const low = numericCount(counts.low);
  return { high, medium, heuristic, low, total: high + medium + heuristic + low };
}

function numericCount(value: unknown): number {
  const numeric = Number(value ?? 0);
  return Number.isFinite(numeric) ? numeric : 0;
}

function TermGroup({ title, terms }: { title: string; terms: string[] }) {
  const { t } = useTranslation();
  return (
    <div>
      <Box variant="awsui-key-label">{title}</Box>
      {terms.length > 0 ? (
        <div style={{ display: "flex", flexWrap: "wrap", gap: "6px", marginTop: "8px" }}>
          {terms.map((term) => <Badge key={term}>{term}</Badge>)}
        </div>
      ) : (
        <Box color="text-body-secondary">{t("spaceDetail.noTerms")}</Box>
      )}
    </div>
  );
}

export function BusinessRelevanceSummary({ behavior }: { behavior?: Record<string, any> | null }) {
  const score = relevanceScore(behavior);
  const tier = relevanceTier(behavior);
  const reasons = relevanceReasons(behavior).slice(0, 2);
  if (score == null && !tier) return <Box color="text-body-secondary">—</Box>;

  return (
    <SpaceBetween size="xxs">
      {score != null && <Box variant="code">{score.toFixed(1)}</Box>}
      {tier && <Badge color={tierBadgeColor(tier)}>{tier}</Badge>}
      {reasons.map((reason) => (
        <Box key={reason} color="text-body-secondary" fontSize="body-s">{reason}</Box>
      ))}
    </SpaceBetween>
  );
}

export function BusinessRelevanceDetails({ behavior }: { behavior?: Record<string, any> | null }) {
  const { t } = useTranslation();
  const score = relevanceScore(behavior);
  const tier = relevanceTier(behavior);
  const reasons = relevanceReasons(behavior);
  if (score == null && !tier && reasons.length === 0) return null;

  return (
    <ExpandableSection
      headerText={t("spaceDetail.businessRelevance")}
      headerDescription={`${score != null ? t("spaceDetail.scoreValue", { score: score.toFixed(1) }) : t("spaceDetail.noScore")}${tier ? ` · ${tier}` : ""}`}
      defaultExpanded
    >
      <SpaceBetween size="m">
        <ColumnLayout columns={2}>
          <div>
            <Box variant="awsui-key-label">{t("spaceDetail.score")}</Box>
            <Box variant="h2">{score != null ? score.toFixed(1) : "—"}</Box>
          </div>
          <div>
            <Box variant="awsui-key-label">{t("spaceDetail.tier")}</Box>
            {tier ? <Badge color={tierBadgeColor(tier)}>{tier}</Badge> : <Box color="text-body-secondary">—</Box>}
          </div>
        </ColumnLayout>
        <div>
          <Box variant="awsui-key-label">{t("spaceDetail.reasons")}</Box>
          {reasons.length > 0 ? (
            <SpaceBetween size="xxs">
              {reasons.map((reason) => <Box key={reason} fontSize="body-s">{reason}</Box>)}
            </SpaceBetween>
          ) : (
            <Box color="text-body-secondary">{t("spaceDetail.noReasons")}</Box>
          )}
        </div>

      </SpaceBetween>
    </ExpandableSection>
  );
}

export function uniqueStrings(values?: unknown): string[] {
  if (!Array.isArray(values)) return [];
  const seen = new Set<string>();
  const unique: string[] = [];
  for (const value of values) {
    if (typeof value !== "string" || seen.has(value)) continue;
    seen.add(value);
    unique.push(value);
  }
  return unique;
}

function relevanceScore(behavior?: Record<string, any> | null): number | null {
  const value = behavior?.business_relevance_score;
  if (value == null || value === "") return null;
  const numeric = Number(value);
  return Number.isFinite(numeric) ? numeric : null;
}

function relevanceTier(behavior?: Record<string, any> | null): string {
  return String(behavior?.business_relevance_tier ?? "").trim();
}

function relevanceReasons(behavior?: Record<string, any> | null): string[] {
  const reasons = behavior?.business_relevance_reasons;
  return Array.isArray(reasons) ? reasons.filter((reason) => typeof reason === "string") : [];
}

function tierBadgeColor(tier: string): "blue" | "green" | "grey" | "red" {
  switch (tier.toLowerCase()) {
    case "high":
      return "green";
    case "medium":
      return "blue";
    case "heuristic":
      return "grey";
    default:
      return "red";
  }
}
