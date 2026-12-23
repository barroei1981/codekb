import { useTranslation } from "react-i18next";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import Box from "@cloudscape-design/components/box";
import KeyValuePairs from "@cloudscape-design/components/key-value-pairs";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import Table from "@cloudscape-design/components/table";
import Badge from "@cloudscape-design/components/badge";
import Alert from "@cloudscape-design/components/alert";
import type { AnalysisStatus, SpaceDetail as SpaceDetailType } from "../../api/client";
import { fmtRunStart, fmtWhenShort } from "./format";
import { buildPipelineItems, getPipelineColumnDefs, PIPELINE_STEP_ORDER, REFRESH_STEP_ORDER } from "./PipelineSteps";
import { BusinessContextPanel } from "./BusinessRelevance";
import { StatBox } from "./StatBox";
import { TokenConsumptionTable } from "./TokenConsumptionTable";

interface CodebaseTabProps {
  space: SpaceDetailType;
  status: AnalysisStatus | null;
}

export default function CodebaseTab({ space, status }: CodebaseTabProps) {
  const { t } = useTranslation();
  const stats = space?.statistics || {};
  const byType = stats.components_by_type || {};
  const byLang = stats.components_by_language || {};
  const languages = Object.keys(byLang);
  // Files CodeKB skipped because their language isn't supported yet (e.g.
  // Swift). Stored as { language: count } in the space statistics.
  const skippedByLang: Record<string, number> = stats.skipped_files || {};
  const skippedLangs = Object.keys(skippedByLang).sort(
    (a, b) => skippedByLang[b] - skippedByLang[a]
  );
  const skippedCount =
    stats.skipped_file_count ??
    skippedLangs.reduce((sum, l) => sum + (skippedByLang[l] || 0), 0);
  const skippedSummary = skippedLangs
    .map((l) => `${l} (${skippedByLang[l]})`)
    .join(", ");
  const memberReferenceProblems: number = stats.member_reference_problem_count ?? 0;
  return (
    <SpaceBetween size="l">
      {skippedCount > 0 && (
        <Alert type="info" header={t("spaceDetail.skippedHeader")}>
          {t("spaceDetail.skippedBody", { count: skippedCount, languages: skippedSummary })}
        </Alert>
      )}
      {memberReferenceProblems > 0 && (
        <Alert type="info">{t("memberRefs.problemCount", { count: memberReferenceProblems })}</Alert>
      )}
      <Container header={<Header variant="h2">{t("spaceDetail.codebaseStatistics")}</Header>}>
        <SpaceBetween size="l">
          <ColumnLayout columns={3} variant="text-grid">
            <StatBox label={t("spaceDetail.components")} value={space!.component_count} detail={t("spaceDetail.componentsDetail")} />
            <StatBox label={t("spaceDetail.linesOfCode")} value={stats.total_lines ? Number(stats.total_lines).toLocaleString() : "—"} detail={t("spaceDetail.linesDetail")} />
            <StatBox label={t("spaceDetail.filesAnalyzed")} value={stats.files_analyzed ?? "—"} detail={t("spaceDetail.filesDetail", { count: languages.length })} />
          </ColumnLayout>
          <ColumnLayout columns={3} variant="text-grid">
            <StatBox label={t("spaceDetail.vectors")} value={space!.vector_count} detail={t("spaceDetail.vectorsDetail")} />
            <StatBox label={t("spaceDetail.languages")} value={languages.length} detail={languages.join(", ") || "—"} />
            <StatBox label={t("spaceDetail.skippedFiles")} value={skippedCount || "—"} detail={skippedCount > 0 ? t("spaceDetail.unsupportedDetail", { languages: skippedLangs.join(", ") }) : t("spaceDetail.allSupportedAnalyzed")} />
          </ColumnLayout>
        </SpaceBetween>
      </Container>

      {/* Space details */}
      <ExpandableSection variant="container" headerText={t("spaceDetail.spaceDetails")}
        headerDescription={t("spaceDetail.spaceDetailsDesc")}>
        <KeyValuePairs columns={2} items={[
          { label: t("spaceDetail.spaceId"), value: <Box variant="code">{space!.space_id}</Box> },
          { label: t("spaceDetail.gitUrl"), value: space!.git_url ? <Box variant="code">{space!.git_url}</Box> : "—" },
          { label: t("spaceDetail.commitHash"), value: space!.git_commit_hash ? <Box variant="code">{space!.git_commit_hash}</Box> : "—" },
          { label: t("spaceDetail.sourceDirectory"), value: <Box variant="code">{space!.source_directory}</Box> },
          { label: t("spaceDetail.version"), value: space!.version },
          {
            label: t("spaceDetail.visibility"),
            value: space!.visibility ? (
              <Badge color={space!.visibility === "public" ? "blue" : "grey"}>
                {space!.visibility === "public" ? t("spaceDetail.public") : t("spaceDetail.private")}
              </Badge>
            ) : (
              "—"
            ),
          },
          { label: t("spaceDetail.createdBy"), value: space!.created_by || "—" },
          {
            label: t("spaceDetail.bedrockModel"),
            value: status?.bedrock_model?.model_id
              ? <Box variant="code">{status.bedrock_model.model_id}</Box>
              : "—",
          },
          {
            label: t("spaceDetail.bedrockRegion"),
            value: status?.bedrock_model?.region
              ? <Box variant="code">{status.bedrock_model.region}</Box>
              : "—",
          },
          {
            label: t("spaceDetail.createdAt"),
            value: space!.created_at
              ? new Date(space!.created_at).toLocaleString(undefined, {
                  year: "numeric",
                  month: "short",
                  day: "2-digit",
                  hour: "2-digit",
                  minute: "2-digit",
                })
              : "—",
          },
          { label: t("spaceDetail.languagesDetected"), value: <SpaceBetween direction="horizontal" size="xs">{languages.map((l) => <Badge key={l} color="blue">{l}</Badge>)}</SpaceBetween> },
          { label: t("spaceDetail.componentsByType"), value: <SpaceBetween size="xxs">{Object.entries(byType).map(([typeName, c]) => <div key={typeName}>{typeName}: {c as number}</div>)}</SpaceBetween> },
          ...(skippedCount > 0 ? [{
            label: t("spaceDetail.skippedUnsupported"),
            value: <SpaceBetween direction="horizontal" size="xs">{skippedLangs.map((l) => <Badge key={l} color="grey">{l}: {skippedByLang[l]}</Badge>)}</SpaceBetween>,
          }] : []),
        ]} />
      </ExpandableSection>

      <TokenConsumptionTable
        usage={status?.token_usage}
        pricingUrl={status?.pricing_url}
        model={status?.bedrock_model}
        estimate={status?.estimate}
      />

      {/* Pipeline history: initial space creation + each space refresh, each a closable window */}
      {((status?.pipeline_steps ?? []).length > 0 ||
        (status?.refresh_pipeline_runs ?? []).length > 0) && (
        <ExpandableSection
          variant="container"
          headerText={t("spaceDetail.analysisPipeline")}
          headerDescription={t("spaceDetail.analysisPipelineDesc")}
        >
          <SpaceBetween size="xs">
            {/* Newest refresh first; chronological #N numbering preserved */}
            {(status?.refresh_pipeline_runs ?? [])
              .map((run, i) => ({ run, num: i + 1 }))
              .reverse()
              .map(({ run, num }, idx) => {
                const when = fmtWhenShort(run.started_at) ?? fmtRunStart(run.steps ?? []);
                return (
                <ExpandableSection
                  key={run.started_at ?? num}
                  headerText={when ? t("spaceDetail.spaceRefreshRunWhen", { num, when }) : t("spaceDetail.spaceRefreshRun", { num })}
                  defaultExpanded={idx === 0}
                >
                  <Table
                    items={buildPipelineItems(run.steps ?? [], REFRESH_STEP_ORDER)}
                    trackBy="step"
                    columnDefinitions={getPipelineColumnDefs(t)}
                  />
                </ExpandableSection>
                );
              })}
            {/* Oldest event (initial creation) at the bottom */}
            {(status?.pipeline_steps ?? []).length > 0 && (
              <ExpandableSection
                headerText={(() => {
                  const when = fmtRunStart(status?.pipeline_steps ?? []);
                  return when
                    ? t("spaceDetail.initialCreationWhen", { when })
                    : t("spaceDetail.initialCreation");
                })()}
                defaultExpanded={(status?.refresh_pipeline_runs ?? []).length === 0}
              >
                <Table
                  items={buildPipelineItems(status?.pipeline_steps ?? [], PIPELINE_STEP_ORDER)}
                  trackBy="step"
                  columnDefinitions={getPipelineColumnDefs(t)}
                />
              </ExpandableSection>
            )}
          </SpaceBetween>
        </ExpandableSection>
      )}
      {status?.business_context && (
        <BusinessContextPanel
          context={status.business_context}
          statistics={status.statistics ?? stats}
          omitLowBusinessRelevance={status.omit_low_business_relevance}
        />
      )}

      {/* Exclusion patterns (fixed when the space was created) */}
      <ExpandableSection variant="container" headerText={t("spaceDetail.exclusionPatterns")}
        headerCounter={`(${(space!.exclude_patterns ?? []).length})`}
        headerDescription={t("spaceDetail.exclusionDesc")}>
        <Box variant="pre">{(space!.exclude_patterns ?? []).join("\n")}</Box>
      </ExpandableSection>
    </SpaceBetween>
  );
}
