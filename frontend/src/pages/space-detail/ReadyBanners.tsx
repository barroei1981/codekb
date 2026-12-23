import type { Dispatch, SetStateAction } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Box from "@cloudscape-design/components/box";
import ButtonDropdown, { ButtonDropdownProps } from "@cloudscape-design/components/button-dropdown";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import Table from "@cloudscape-design/components/table";
import { FlashbarProps } from "@cloudscape-design/components/flashbar";
import Alert from "@cloudscape-design/components/alert";
import ProgressBar from "@cloudscape-design/components/progress-bar";
import { api, type AnalysisStatus, type RefreshPipelineRun, type SpaceDetail as SpaceDetailType } from "../../api/client";
import { buildPipelineItems, getPipelineColumnDefs, REFRESH_STEP_ORDER } from "./PipelineSteps";

interface RefreshRunBannerProps {
  status: AnalysisStatus | null;
  liveRefreshRun: RefreshPipelineRun | undefined;
}

// An Alert, not a Flashbar item: the in-progress Flashbar is a solid blue
// fill, which makes the nested progress bar and step table unreadable.
export function RefreshBanner({ status, space, liveRefreshRun }: RefreshRunBannerProps & { space: SpaceDetailType }) {
  const { t } = useTranslation();
  return (
    <Alert type="info" header={t("spaceDetail.refreshInProgress")}>
      <SpaceBetween size="s">
        <StatusIndicator type="in-progress">
          {status?.current_step
            ? t(`spaceDetail.step.${status.current_step}`, { defaultValue: status.current_step })
            : t("spaceDetail.startingRefresh")}
        </StatusIndicator>
        {status?.resumed && <Box fontSize="body-s">{t("spaceDetail.resumedNote")}</Box>}
        <Box color="text-body-secondary" fontSize="body-s">
          {t("spaceDetail.refreshSnapshotNote", { commit: space!.git_commit_hash ? ` (${space!.git_commit_hash.slice(0, 7)})` : "" })}
        </Box>
        {status?.current_step === "summarize_changed" &&
          status.summarize_total != null &&
          status.summarize_total > 0 && (
            <ProgressBar
              value={status.summarize_percent ?? 0}
              description={t("spaceDetail.summarizedChanged", { done: status.summarize_done ?? 0, total: status.summarize_total })}
              label={t("spaceDetail.aiSummarization")}
            />
          )}
        {(liveRefreshRun?.steps ?? []).length > 0 && (
          <ExpandableSection headerText={t("spaceDetail.refreshSteps")} variant="footer">
            <Table
              items={buildPipelineItems(
                liveRefreshRun?.steps ?? [],
                REFRESH_STEP_ORDER,
                status?.current_step,
              )}
              trackBy="step"
              columnDefinitions={getPipelineColumnDefs(t)}
              variant="embedded"
            />
          </ExpandableSection>
        )}
      </SpaceBetween>
    </Alert>
  );
}

export function RefreshFailedBanner({ status, liveRefreshRun }: RefreshRunBannerProps) {
  const { t } = useTranslation();
  return (
    <Alert type="error" header={t("spaceDetail.refreshFailed")}>
      <SpaceBetween size="s">
        <Box variant="p">
          {t("spaceDetail.refreshFailedNote")}
        </Box>
        {status?.error && (
          <Box variant="p">
            <span style={{ whiteSpace: "pre-wrap" }}>{status.error}</span>
          </Box>
        )}
        {(liveRefreshRun?.steps ?? []).length > 0 && (
          <ExpandableSection headerText={t("spaceDetail.refreshSteps")} variant="footer">
            <Table
              items={buildPipelineItems(liveRefreshRun?.steps ?? [], REFRESH_STEP_ORDER)}
              trackBy="step"
              columnDefinitions={getPipelineColumnDefs(t)}
              variant="embedded"
            />
          </ExpandableSection>
        )}
      </SpaceBetween>
    </Alert>
  );
}

interface BannerItemsInput {
  status: AnalysisStatus | null;
  spaceId: string | undefined;
  overviewLanguageItems: ButtonDropdownProps.Items;
  overviewEnabled: boolean;
  isRefreshing: boolean;
  setSpace: Dispatch<SetStateAction<SpaceDetailType | null>>;
  loadStatus: () => Promise<unknown>;
  showError: (message: string) => void;
  lockedReason?: string;
}

export function buildBannerItems(
  t: TFunction,
  { status, spaceId, overviewLanguageItems, overviewEnabled, isRefreshing, setSpace, loadStatus, showError, lockedReason }: BannerItemsInput,
): FlashbarProps.MessageDefinition[] {
  const hasStaleOverviews = (status?.space_overview_docs ?? []).some((doc) => doc.stale === true);
  const refreshErrors = status?.refresh_errors ?? [];
  const refreshWarning = status?.refresh_warning;
  const bannerItems: FlashbarProps.MessageDefinition[] = [];
  if (refreshWarning) {
    bannerItems.push({
      type: "warning",
      content: refreshWarning,
      dismissible: true,
      onDismiss: () => {/* allow dismiss */},
      id: "refresh-warning",
    });
  }
  if (hasStaleOverviews) {
    bannerItems.push({
      type: "warning",
      content: t("spaceDetail.staleOverviews"),
      action: (
        <ButtonDropdown
          items={overviewLanguageItems}
          disabled={!overviewEnabled || isRefreshing || !!lockedReason}
          disabledReason={
            !overviewEnabled
              ? t("spaceDetail.overviewDisabled")
              : lockedReason
          }
          ariaLabel={t("spaceDetail.overviewLanguageLabel")}
          expandToViewport
          onItemClick={async ({ detail }) => {
            if (!spaceId) return;
            try {
              await api.generateOverview(spaceId, detail.id);
              setSpace((prev) => (prev ? { ...prev, overview_language: detail.id } : prev));
              await loadStatus();
            } catch (e: any) {
              showError(t("spaceDetail.errStartOverview", { message: e.message }));
            }
          }}
        >
          {t("spaceDetail.regenerateOverview")}
        </ButtonDropdown>
      ),
      dismissible: true,
      onDismiss: () => {/* allow dismiss */},
      id: "stale-overviews",
    });
  }
  if (refreshErrors.length > 0) {
    bannerItems.push({
      type: "warning",
      content: (
        <SpaceBetween size="xs">
          <span>{t("spaceDetail.vectorOpsFailed", { count: refreshErrors.length })}</span>
          <ExpandableSection headerText={t("spaceDetail.showAffectedIds")} variant="footer">
            <SpaceBetween size="xxs">
              {refreshErrors.map((id) => (
                <Box key={id} variant="code" fontSize="body-s">{id}</Box>
              ))}
            </SpaceBetween>
          </ExpandableSection>
        </SpaceBetween>
      ),
      dismissible: true,
      onDismiss: () => {/* allow dismiss */},
      id: "refresh-errors",
    });
  }
  return bannerItems;
}
