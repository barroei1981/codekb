import { useEffect, useState, useCallback } from "react";
import { useParams, useNavigate, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import SpaceBetween from "@cloudscape-design/components/space-between";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Tabs from "@cloudscape-design/components/tabs";
import Flashbar, { FlashbarProps } from "@cloudscape-design/components/flashbar";
import Modal from "@cloudscape-design/components/modal";
import Spinner from "@cloudscape-design/components/spinner";
import Badge from "@cloudscape-design/components/badge";
import { api, ApiError } from "../api/client";
import { SpaceStatusIndicator } from "../components/SpaceStatusIndicator";
import { useComponentExplorer } from "./space-detail/useComponentExplorer";
import { useOverviewDocs } from "./space-detail/useOverviewDocs";
import { useSpaceStatus } from "./space-detail/useSpaceStatus";
import { Breadcrumbs } from "./space-detail/Breadcrumbs";
import SpaceRunActions, { busyMessage, lockedReason, type ShowFlash } from "./space-detail/SpaceRunActions";
import {
  AccessDeniedView,
  AnalyzingView,
  DeletingView,
  FailedView,
  NotFoundView,
  PendingUploadView,
  StatusErrorView,
  StatusUnavailableView,
  WaitingView,
} from "./space-detail/StatusViews";
import { buildBannerItems, RefreshBanner, RefreshFailedBanner } from "./space-detail/ReadyBanners";
import OverviewDocsTab from "./space-detail/OverviewDocsTab";
import ComponentsTab from "./space-detail/ComponentsTab";
import SemanticSearchTab from "./space-detail/SemanticSearchTab";
import CodebaseTab from "./space-detail/CodebaseTab";
import ExportMenu from "./space-detail/ExportMenu";
import TrendPanel from "./space-detail/TrendPanel";
import SpaceSettingsPanel from "./space-detail/settings/SpaceSettingsPanel";

export default function SpaceDetail() {
  const { t } = useTranslation();
  const { spaceId } = useParams<{ spaceId: string }>();
  const navigate = useNavigate();
  const [flash, setFlash] = useState<FlashbarProps.MessageDefinition[]>([]);
  const showFlash = useCallback<ShowFlash>((type, content) => {
    setFlash([{ type, content, dismissible: true, onDismiss: () => setFlash([]) }]);
  }, []);
  const showError = useCallback((msg: string) => showFlash("error", msg), [showFlash]);

  // Delete confirmation
  const [deleteVisible, setDeleteVisible] = useState(false);
  const [deleting, setDeleting] = useState(false);

  // Refresh
  const [refreshing, setRefreshing] = useState(false);
  // System-wide exclusion patterns, to warn before refreshing a space whose
  // own (immutable) patterns differ from them.
  const [systemPatterns, setSystemPatterns] = useState<string[] | null>(null);
  const [refreshConfirmVisible, setRefreshConfirmVisible] = useState(false);

  const explorer = useComponentExplorer(spaceId, showError);

  useEffect(() => {
    api
      .getConfig()
      .then((c) => {
        setSystemPatterns(c.exclude_patterns);
        setOverviewEnabled(c.overview_generation_enabled);
      })
      .catch(() => {});
  }, []);

  const {
    space,
    setSpace,
    status,
    loading,
    accessError,
    spaceUnavailable,
    statusUnavailable,
    loadStatus,
    loadSpace,
    reload,
  } = useSpaceStatus(spaceId, showError);

  const isRefreshFailed = status?.status === "REFRESH_FAILED";

  // Writes 409 server-side during refresh; disable rather than surface errors.
  const isRefreshing = status?.status === "REFRESHING";

  const overview = useOverviewDocs(spaceId, status, space, { setSpace, loadStatus, accessError, isRefreshing, showError });
  const [overviewEnabled, setOverviewEnabled] = useState(true);
  const [searchParams, setSearchParams] = useSearchParams();
  const [activeTabId, setActiveTabId] = useState(() => searchParams.get("tab") || "codebase");

  const handleConfirmDelete = async () => {
    const id = space?.space_id ?? spaceId;
    if (!id) return;
    setDeleting(true);
    try {
      await api.deleteSpace(id);
      setDeleteVisible(false);
      navigate("/");
    } catch (e: any) {
      // Close the dialog either way — the flash explains the failure, so the
      // confirm popup shouldn't linger (e.g. a write_denied authz refusal).
      setDeleteVisible(false);
      const msg =
        e instanceof ApiError && e.isAuthz
          ? e.displayMessage
          : busyMessage(t, e) ?? t("spaceDetail.errDeleteFailed", { message: e.message });
      showError(msg);
    } finally {
      setDeleting(false);
    }
  };

  const handleRefresh = async () => {
    if (!spaceId) return;
    setRefreshing(true);
    try {
      await api.refreshSpace(spaceId);
      await loadStatus();
    } catch (e: any) {
      const busy = busyMessage(t, e);
      if (busy) await loadStatus();
      const msg = busy
        ? busy
        : e.message?.includes("is busy")
        ? t("spaceDetail.errRefreshBusy")
        : e.message?.includes("upload-sourced")
        ? t("spaceDetail.errRefreshUploadUnsupported")
        : t("spaceDetail.errRefreshFailed", { message: e.message });
      showError(msg);
    } finally {
      setRefreshing(false);
    }
  };

  const requestRefresh = () => {
    if (isRefreshing) return;
    const spacePatterns = space?.exclude_patterns ?? [];
    const differs =
      systemPatterns !== null &&
      (systemPatterns.length !== spacePatterns.length ||
        systemPatterns.some((p) => !spacePatterns.includes(p)));
    if (differs) setRefreshConfirmVisible(true);
    else handleRefresh();
  };


  if (loading) {
    return <Box textAlign="center" padding="xxl"><Spinner size="large" /></Box>;
  }

  // A sticky read denial: show the reason (plus a reconnect link if the token
  // expired) instead of the space. Polling has stopped; transient 503s don't reach here.
  if (accessError) {
    return <AccessDeniedView spaceId={spaceId} accessError={accessError} navigate={navigate} />;
  }

  // Transient 503 on the status endpoint: show a retryable banner (the effect
  // above auto-retries) instead of falling through to the "not found" view.
  if (statusUnavailable && !status) {
    return <StatusUnavailableView spaceId={spaceId} navigate={navigate} loadStatus={loadStatus} />;
  }

  const currentStatus = status?.status ?? "NOT_FOUND";
  const changeLockedReason = lockedReason(t, status?.lock);
  // SpaceBetween wraps every element in its own gap, even one that renders nothing.
  const runActions = (status?.lock || currentStatus === "STOPPED") && (
    <SpaceRunActions spaceId={spaceId!} status={status} loadStatus={loadStatus} showFlash={showFlash} />
  );

  const deleteModal = (
    <Modal
      visible={deleteVisible}
      onDismiss={() => setDeleteVisible(false)}
      header={t("spaceDetail.deleteHeader")}
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button onClick={() => setDeleteVisible(false)}>{t("common.cancel")}</Button>
            <Button variant="primary" loading={deleting} onClick={handleConfirmDelete}>
              {t("spaceDetail.delete")}
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      {t("spaceDetail.deleteConfirmPrefix")}{" "}<Box variant="code">{space?.space_id ?? spaceId}</Box>{t("spaceDetail.deleteConfirmSuffix")}{" "}{t("spaceDetail.deleteWarning")}
    </Modal>
  );

  const refreshConfirmModal = (
    <Modal
      visible={refreshConfirmVisible}
      onDismiss={() => setRefreshConfirmVisible(false)}
      header={t("spaceDetail.refreshConfirmHeader")}
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button onClick={() => setRefreshConfirmVisible(false)}>{t("common.cancel")}</Button>
            <Button
              variant="primary"
              onClick={() => {
                setRefreshConfirmVisible(false);
                handleRefresh();
              }}
            >
              {t("spaceDetail.refreshWithOriginal")}
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      {t("spaceDetail.refreshConfirmBody")}
    </Modal>
  );

  // ── Deleting ─────────────────────────────────────────────────────────
  if (currentStatus === "DELETING") {
    return <DeletingView spaceId={spaceId} status={status} flash={flash} navigate={navigate} />;
  }

  // ── Analyzing ────────────────────────────────────────────────────────
  // Refresh uses the Ready view; it lands here only with no snapshot to show.
  const refreshWithoutSnapshot = isRefreshing && !space;
  if (
    currentStatus === "ANALYZING" ||
    currentStatus === "SUBMITTED" ||
    currentStatus === "SUMMARIZING" ||
    refreshWithoutSnapshot
  ) {
    return (
      <AnalyzingView
        spaceId={spaceId}
        status={status}
        flash={flash}
        navigate={navigate}
        refreshWithoutSnapshot={refreshWithoutSnapshot}
        runActions={runActions}
      />
    );
  }

  // ── Failed ───────────────────────────────────────────────────────────
  if (currentStatus === "FAILED") {
    return (
      <FailedView
        spaceId={spaceId}
        status={status}
        flash={flash}
        navigate={navigate}
        setDeleteVisible={setDeleteVisible}
        deleteModal={deleteModal}
        lockedReason={changeLockedReason}
        runActions={runActions}
      />
    );
  }

  // ── Not found ────────────────────────────────────────────────────────
  if (currentStatus === "NOT_FOUND" && !space) {
    return <NotFoundView spaceId={spaceId} navigate={navigate} />;
  }

  if (currentStatus === "PENDING_UPLOAD") {
    return <PendingUploadView spaceId={spaceId} status={status} flash={flash} navigate={navigate} />;
  }
  if (currentStatus === "ERROR" && !space) {
    return <StatusErrorView spaceId={spaceId} status={status} navigate={navigate} reload={reload} />;
  }

  // ── Waiting for space data to load ───────────────────────────────
  if (!space) {
    return <WaitingView spaceId={spaceId} navigate={navigate} spaceUnavailable={spaceUnavailable} loadSpace={loadSpace} />;
  }

  // ── Ready ────────────────────────────────────────────────────────────
  // Business relevance is only meaningful for spaces analyzed with the
  // "business relevance scoring optimization" turned on (persisted as
  // omit_low_business_relevance in the space status). Hide it everywhere
  // otherwise, since the stored scores are not trustworthy/intended.
  const showBusinessRelevance = status?.omit_low_business_relevance === true;

  const refreshResult = status?.refresh_result;

  const liveRefreshRun = (status?.refresh_pipeline_runs ?? []).slice(-1)[0];
  const bannerItems = buildBannerItems(t, {
    status,
    spaceId,
    overviewLanguageItems: overview.overviewLanguageItems,
    overviewEnabled,
    isRefreshing,
    setSpace,
    loadStatus,
    showError,
    lockedReason: changeLockedReason,
  });

  return (
    <SpaceBetween size="l">
      <Breadcrumbs spaceId={spaceId!} navigate={navigate} />
      <Flashbar items={[...flash, ...bannerItems]} />

      <Header variant="h1"
        info={
          <SpaceBetween direction="horizontal" size="xs">
            {isRefreshing
              ? <StatusIndicator type="in-progress">{t("common.statusRefreshing")}</StatusIndicator>
              : isRefreshFailed
              ? <StatusIndicator type="error">{t("spaceDetail.refreshFailed")}</StatusIndicator>
              : <SpaceStatusIndicator status={currentStatus === "STOPPED" ? "STOPPED" : "READY"} fallback={null} />}
            {space!.visibility && (
              <Badge color={space!.visibility === "public" ? "blue" : "grey"}>
                {space!.visibility === "public" ? t("spaceDetail.public") : t("spaceDetail.private")}
              </Badge>
            )}
          </SpaceBetween>
        }
        description={(space!.space_name || status?.space_name) ? space!.space_id : undefined}
        actions={<SpaceBetween direction="horizontal" size="xs">
          <Button onClick={() => navigate("/")}>{t("spaceDetail.backToSpaces")}</Button>
          <ExportMenu spaceId={spaceId!} showError={showError} />
          {status?.git_url != null && (
            <Button
              loading={refreshing || isRefreshing}
              disabled={refreshing || isRefreshing || !!changeLockedReason}
              disabledReason={changeLockedReason}
              onClick={requestRefresh}
            >
              {t("spaceDetail.refreshSpace")}
            </Button>
          )}
          <Button onClick={() => setDeleteVisible(true)} disabled={isRefreshing || !!changeLockedReason} disabledReason={changeLockedReason}>{t("spaceDetail.delete")}</Button>
        </SpaceBetween>}>
        {space!.space_name || status?.space_name || space!.space_id}
      </Header>

      {runActions}
      {isRefreshing && <RefreshBanner status={status} space={space!} liveRefreshRun={liveRefreshRun} />}
      {isRefreshFailed && <RefreshFailedBanner status={status} liveRefreshRun={liveRefreshRun} />}
      <SpaceSettingsPanel
        spaceId={spaceId!}
        modelId={status?.model_id ?? null}
        loadStatus={loadStatus}
        lockedReason={changeLockedReason}
      />
      <TrendPanel spaceId={spaceId!} />

      {/* Last refresh summary */}
      {refreshResult && (
        <Container header={<Header variant="h3">{t("spaceDetail.lastRefresh")}</Header>}>
          <ColumnLayout columns={4} variant="text-grid">
            <div>
              <Box variant="awsui-key-label">{t("spaceDetail.files")}</Box>
              <Box variant="p">
                {t("spaceDetail.filesSummary", { added: refreshResult.files_added, modified: refreshResult.files_modified, removed: refreshResult.files_removed })}
              </Box>
            </div>
            <div>
              <Box variant="awsui-key-label">{t("spaceDetail.components")}</Box>
              <Box variant="p">
                {t("spaceDetail.componentsSummary", { added: refreshResult.components_added, removed: refreshResult.components_removed, reprocessed: refreshResult.components_reprocessed })}
              </Box>
            </div>
            <div>
              <Box variant="awsui-key-label">{t("spaceDetail.vectors")}</Box>
              <Box variant="p">
                {t("spaceDetail.vectorsSummary", { upserted: refreshResult.vectors_upserted, deleted: refreshResult.vectors_deleted })}
              </Box>
            </div>
            <div>
              <Box variant="awsui-key-label">{t("spaceDetail.duration")}</Box>
              <Box variant="p">
                {refreshResult.duration_s < 60
                  ? `${Math.round(refreshResult.duration_s)}s`
                  : `${Math.floor(refreshResult.duration_s / 60)}m ${Math.round(refreshResult.duration_s % 60)}s`}
              </Box>
            </div>
          </ColumnLayout>
        </Container>
      )}

      {/* Primary features — tabs first */}
      <Tabs
        activeTabId={activeTabId}
        onChange={({ detail }) => {
          setActiveTabId(detail.activeTabId);
          setSearchParams(
            (prev) => {
              prev.set("tab", detail.activeTabId);
              return prev;
            },
            { replace: true },
          );
        }}
        tabs={[
        {
          label: t("spaceDetail.tabCodebase"),
          id: "codebase",
          content: <CodebaseTab space={space!} status={status} />,
        },
        {
          label: t("spaceDetail.tabOverview"),
          id: "overview-docs",
          content: <OverviewDocsTab overview={overview} status={status} overviewEnabled={overviewEnabled} isRefreshing={isRefreshing} lockedReason={changeLockedReason} />,
        },
        {
          label: t("spaceDetail.tabSyntactic"),
          id: "components",
          content: <ComponentsTab explorer={explorer} showBusinessRelevance={showBusinessRelevance} />,
        },
        {
          label: t("spaceDetail.tabSemantic"),
          id: "semantic",
          content: <SemanticSearchTab explorer={explorer} showBusinessRelevance={showBusinessRelevance} />,
        },
      ]} />
      {deleteModal}
      {refreshConfirmModal}
    </SpaceBetween>
  );
}
