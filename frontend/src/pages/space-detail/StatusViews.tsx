import type { ReactNode } from "react";
import type { NavigateFunction } from "react-router-dom";
import { useTranslation } from "react-i18next";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import KeyValuePairs from "@cloudscape-design/components/key-value-pairs";
import Table from "@cloudscape-design/components/table";
import Flashbar, { FlashbarProps } from "@cloudscape-design/components/flashbar";
import Spinner from "@cloudscape-design/components/spinner";
import Alert from "@cloudscape-design/components/alert";
import ProgressBar from "@cloudscape-design/components/progress-bar";
import { ApiError, GIT_CREDS_PATH, type AnalysisStatus } from "../../api/client";
import { Breadcrumbs } from "./Breadcrumbs";
import { TokenConsumptionTable } from "./TokenConsumptionTable";
import { SpaceStatusIndicator } from "../../components/SpaceStatusIndicator";
import { buildPipelineItems, getPipelineColumnDefs, PIPELINE_STEP_ORDER, REFRESH_STEP_ORDER } from "./PipelineSteps";
import { BusinessContextPanel } from "./BusinessRelevance";

export function AccessDeniedView({ spaceId, accessError, navigate }: { spaceId: string | undefined; accessError: ApiError; navigate: NavigateFunction }) {
  const { t } = useTranslation();
  const expired = accessError.isExpiredCredentials;
  return (
    <SpaceBetween size="l">
      <Breadcrumbs spaceId={spaceId!} navigate={navigate} />
      <Alert
        type="error"
        header={expired ? t("spaceDetail.accessExpiredHeader") : t("spaceDetail.accessDeniedHeader")}
        action={
          expired ? (
            <Button onClick={() => navigate(GIT_CREDS_PATH)}>{t("spaceDetail.gitCredentials")}</Button>
          ) : undefined
        }
      >
        {accessError.message}
      </Alert>
    </SpaceBetween>
  );
}

export function StatusUnavailableView({ spaceId, navigate, reload }: { spaceId: string | undefined; navigate: NavigateFunction; reload: () => Promise<unknown> }) {
  const { t } = useTranslation();
  return (
    <SpaceBetween size="l">
      <Breadcrumbs spaceId={spaceId!} navigate={navigate} />
      <Alert
        type="warning"
        header={t("spaceDetail.gitPermHeader")}
        action={<Button onClick={() => reload()}>{t("spaceDetail.retry")}</Button>}
      >
        {t("spaceDetail.gitProviderUnreachable")}
      </Alert>
    </SpaceBetween>
  );
}

/** The server could not read this space; the page keeps asking, since a later read may work. */
export function StatusErrorView({ spaceId, status, navigate, reload }: { spaceId: string | undefined; status: AnalysisStatus | null; navigate: NavigateFunction; reload: () => Promise<unknown> }) {
  const { t } = useTranslation();
  return (
    <SpaceBetween size="l">
      <Breadcrumbs spaceId={spaceId!} navigate={navigate} />
      <Alert
        type="warning"
        header={t("common.statusUnavailable")}
        action={<Button onClick={() => reload()}>{t("spaceDetail.retry")}</Button>}
      >
        {status?.error}
      </Alert>
    </SpaceBetween>
  );
}

export function PendingUploadView({ spaceId, status, flash, navigate }: { spaceId: string | undefined; status: AnalysisStatus | null; flash: FlashbarProps.MessageDefinition[]; navigate: NavigateFunction }) {
  const { t } = useTranslation();
  return (
    <SpaceBetween size="l">
      <Breadcrumbs spaceId={spaceId!} navigate={navigate} />
      <Flashbar items={flash} />
      <Header
        variant="h1"
        info={<SpaceStatusIndicator status="PENDING_UPLOAD" fallback={null} />}
        description={status?.space_name ? spaceId : undefined}
        actions={<Button onClick={() => navigate("/")}>{t("spaceDetail.backToSpaces")}</Button>}
      >
        {status?.space_name || spaceId}
      </Header>
      <Alert type="info">{t("spaceDetail.pendingUpload")}</Alert>
    </SpaceBetween>
  );
}

export function DeletingView({ spaceId, status, flash, navigate }: { spaceId: string | undefined; status: AnalysisStatus | null; flash: FlashbarProps.MessageDefinition[]; navigate: NavigateFunction }) {
  const { t } = useTranslation();
  return (
    <SpaceBetween size="l">
      <Breadcrumbs spaceId={spaceId!} navigate={navigate} />
      <Flashbar items={flash} />
      <Header variant="h1" description={status?.space_name ? spaceId : undefined}>
        {status?.space_name || spaceId}
      </Header>
      <Container header={<Header variant="h2">{t("spaceDetail.deletingHeader")}</Header>}>
        <SpaceBetween size="xs">
          <StatusIndicator type="in-progress">
            {t("spaceDetail.deletingStatus")}
          </StatusIndicator>
          <Box color="text-body-secondary" fontSize="body-s">
            {t("spaceDetail.deletingNote")}
          </Box>
        </SpaceBetween>
      </Container>
    </SpaceBetween>
  );
}

export function AnalyzingView({ spaceId, status, flash, navigate, refreshWithoutSnapshot, runActions }: { runActions: ReactNode; spaceId: string | undefined; status: AnalysisStatus | null; flash: FlashbarProps.MessageDefinition[]; navigate: NavigateFunction; refreshWithoutSnapshot: boolean }) {
  const { t } = useTranslation();
  // Refresh steps live in the latest refresh run, analysis in pipeline_steps.
  const stepOrder = refreshWithoutSnapshot ? REFRESH_STEP_ORDER : PIPELINE_STEP_ORDER;
  const steps = refreshWithoutSnapshot
    ? (status?.refresh_pipeline_runs ?? []).slice(-1)[0]?.steps ?? []
    : status?.pipeline_steps ?? [];
  return (
    <SpaceBetween size="l">
      <Breadcrumbs spaceId={spaceId!} navigate={navigate} />
      <Flashbar items={flash} />
      <Header variant="h1" description={status?.space_name ? spaceId : undefined}>
        {status?.space_name || spaceId}
      </Header>
      {runActions}
      <Container header={<Header variant="h2">{refreshWithoutSnapshot ? t("spaceDetail.refreshInProgress") : t("spaceDetail.analysisInProgress")}</Header>}>
        <SpaceBetween size="l">
          <SpaceBetween size="xs">
            <StatusIndicator type="in-progress">
              {status?.current_step
                ? t(`spaceDetail.step.${status.current_step}`, { defaultValue: status.current_step })
                : refreshWithoutSnapshot
                ? t("spaceDetail.startingRefresh")
                : t("spaceDetail.startingAnalysis")}
            </StatusIndicator>
            {status?.resumed && <Box fontSize="body-s">{t("spaceDetail.resumedNote")}</Box>}
            {(status?.current_step === "summarize" || status?.current_step === "summarize_changed") && status.summarize_total != null && status.summarize_total > 0 && (
              <ProgressBar
                value={status.summarize_percent ?? 0}
                description={t("spaceDetail.summarizedProgress", { done: status.summarize_done ?? 0, total: status.summarize_total })}
                additionalInfo={t("spaceDetail.summarizeInfo")}
                label={t("spaceDetail.aiSummarization")}
                resultText={t("spaceDetail.summarizedResult", { total: status.summarize_total })}
              />
            )}
            {status?.business_context && (
              <BusinessContextPanel
                context={status.business_context}
                statistics={status.statistics}
                omitLowBusinessRelevance={status.omit_low_business_relevance}
              />
            )}
            <Box color="text-body-secondary" fontSize="body-s">
              {t("spaceDetail.autoRefresh5")}
            </Box>
          </SpaceBetween>
          {status?.git_url && (
            <KeyValuePairs columns={2} items={[
              { label: t("spaceDetail.repository"), value: <Box variant="code">{status.git_url}</Box> },
              { label: t("spaceDetail.branch"), value: <Box variant="code">{status.branch ?? "main"}</Box> },
              ...(status.git_commit_hash
                ? [{ label: t("spaceDetail.commit"), value: <Box variant="code">{status.git_commit_hash.slice(0, 12)}</Box> }]
                : []),
              ...(status.created_by ? [{ label: t("spaceDetail.createdBy"), value: status.created_by }] : []),
              // started_at is set at creation; created_at only lands at READY, so fall back.
              // Rendered in UTC to match the Pipeline steps table below.
              ...(status.started_at || status.created_at
                ? [{
                    label: t("spaceDetail.created"),
                    value: new Date((status.started_at ?? status.created_at)!).toLocaleString([], {
                      year: "numeric",
                      month: "short",
                      day: "2-digit",
                      hour: "2-digit",
                      minute: "2-digit",
                      timeZone: "UTC",
                    }) + " UTC",
                  }]
                : []),
            ]} />
          )}
          {status?.statistics &&
            (status.statistics.total_lines != null || status.statistics.files_analyzed != null) && (
              <SpaceBetween size="xs">
                <Box color="text-body-secondary" fontSize="body-s">
                  {t("spaceDetail.repoScale")}
                </Box>
                <KeyValuePairs columns={3} items={[
                  {
                    label: t("spaceDetail.linesOfCode"),
                    value: status.statistics.total_lines != null
                      ? Number(status.statistics.total_lines).toLocaleString()
                      : "—",
                  },
                  { label: t("spaceDetail.filesAnalyzed"), value: status.statistics.files_analyzed ?? "—" },
                  {
                    label: t("spaceDetail.languages"),
                    value: Object.keys(status.statistics.components_by_language ?? {}).join(", ") || "—",
                  },
                ]} />
              </SpaceBetween>
            )}
          {steps.length > 0 && (
            <Table
              items={buildPipelineItems(steps, stepOrder, status?.current_step)}
              trackBy="step"
              header={<Header variant="h3">{t("spaceDetail.pipelineSteps")}</Header>}
              columnDefinitions={getPipelineColumnDefs(t)}
            />
          )}
        </SpaceBetween>
      </Container>
    </SpaceBetween>
  );
}

export function FailedView({ spaceId, status, flash, navigate, setDeleteVisible, deleteModal, lockedReason, runActions }: {
  spaceId: string | undefined;
  status: AnalysisStatus | null;
  flash: FlashbarProps.MessageDefinition[];
  navigate: NavigateFunction;
  setDeleteVisible: (visible: boolean) => void;
  deleteModal: ReactNode;
  lockedReason: string | undefined;
  runActions: ReactNode;
}) {
  const { t } = useTranslation();
  const stopped = status?.stop_reason === "stopped";
  const resumePending = status?.resume_pending === true;
  const failureText = stopped
    ? t("spaceRun.analysisStoppedBody")
    : status?.failure_reason === "resume_source_unavailable"
    ? t("spaceDetail.resumeSourceUnavailable")
    : status?.error;
  return (
    <SpaceBetween size="l">
      <Breadcrumbs spaceId={spaceId!} navigate={navigate} />
      <Flashbar items={flash} />
      <Header variant="h1" info={<SpaceStatusIndicator status={stopped ? "STOPPED" : "FAILED"} fallback={null} />}
        description={status?.space_name ? spaceId : undefined}
        actions={<SpaceBetween direction="horizontal" size="xs">
          <Button onClick={() => navigate("/")}>{t("spaceDetail.backToSpaces")}</Button>
          {!resumePending && (
            <Button onClick={() => setDeleteVisible(true)} disabled={!!lockedReason} disabledReason={lockedReason}>{t("spaceDetail.delete")}</Button>
          )}
        </SpaceBetween>}>
        {status?.space_name || spaceId}
      </Header>
      {runActions}
      {resumePending ? (
        <Alert type="info">{t("spaceDetail.resumePending")}</Alert>
      ) : (
        <Container header={<Header variant="h2">{t("spaceDetail.analysisFailed")}</Header>}>
          <SpaceBetween size="m">
            {failureText ? (
              <Box variant="p">
                <span style={{ whiteSpace: "pre-wrap" }}>{failureText}</span>
              </Box>
            ) : (
              <Box variant="p">
                {t("spaceDetail.analysisFailedBody")}
              </Box>
            )}
          </SpaceBetween>
        </Container>
      )}
      {status?.token_usage && (
        <TokenConsumptionTable usage={status.token_usage} pricingUrl={status.pricing_url} model={status.bedrock_model} />
      )}
      {deleteModal}
    </SpaceBetween>
  );
}

export function NotFoundView({ spaceId, navigate }: { spaceId: string | undefined; navigate: NavigateFunction }) {
  const { t } = useTranslation();
  return (
    <SpaceBetween size="l">
      <Breadcrumbs spaceId={spaceId!} navigate={navigate} />
      <Box textAlign="center" padding="xxl">
        <b>{t("spaceDetail.spaceNotFound")}</b>
        <Box padding={{ top: "s" }}><Button onClick={() => navigate("/")}>{t("spaceDetail.backToSpaces")}</Button></Box>
      </Box>
    </SpaceBetween>
  );
}

export function WaitingView({ spaceId, navigate, spaceUnavailable, loadSpace }: { spaceId: string | undefined; navigate: NavigateFunction; spaceUnavailable: boolean; loadSpace: () => Promise<unknown> }) {
  const { t } = useTranslation();
  // Transient 503 loading the detail: show a retryable banner (the effect above
  // also auto-retries) rather than a spinner that never resolves.
  if (spaceUnavailable) {
    return (
      <SpaceBetween size="l">
        <Breadcrumbs spaceId={spaceId!} navigate={navigate} />
        <Alert
          type="warning"
          header={t("spaceDetail.gitPermHeader")}
          action={<Button onClick={() => loadSpace()}>{t("spaceDetail.retry")}</Button>}
        >
          {t("spaceDetail.gitProviderUnreachable")}
        </Alert>
      </SpaceBetween>
    );
  }
  return <Box textAlign="center" padding="xxl"><Spinner size="large" /></Box>;
}
