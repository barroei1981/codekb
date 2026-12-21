import { useEffect, useState, useCallback } from "react";
import { useParams, useNavigate, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import SpaceBetween from "@cloudscape-design/components/space-between";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Input from "@cloudscape-design/components/input";
import Select from "@cloudscape-design/components/select";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Tabs from "@cloudscape-design/components/tabs";
import Table from "@cloudscape-design/components/table";
import Flashbar, { FlashbarProps } from "@cloudscape-design/components/flashbar";
import Modal from "@cloudscape-design/components/modal";
import Spinner from "@cloudscape-design/components/spinner";
import Badge from "@cloudscape-design/components/badge";
import { api, ApiError } from "../api/client";
import { BusinessRelevanceSummary } from "./space-detail/BusinessRelevance";
import { ComponentDetail } from "./space-detail/ComponentDetail";
import { TYPE_OPTIONS, useComponentExplorer } from "./space-detail/useComponentExplorer";
import { useOverviewDocs } from "./space-detail/useOverviewDocs";
import { useSpaceStatus } from "./space-detail/useSpaceStatus";
import { Breadcrumbs } from "./space-detail/Breadcrumbs";
import {
  AccessDeniedView,
  AnalyzingView,
  DeletingView,
  FailedView,
  NotFoundView,
  StatusUnavailableView,
  WaitingView,
} from "./space-detail/StatusViews";
import { buildBannerItems, RefreshBanner, RefreshFailedBanner } from "./space-detail/ReadyBanners";
import OverviewDocsTab from "./space-detail/OverviewDocsTab";
import CodebaseTab from "./space-detail/CodebaseTab";

export default function SpaceDetail() {
  const { t } = useTranslation();
  const typeOptions = TYPE_OPTIONS.map((o) => ({ label: t(o.labelKey), value: o.value }));
  const { spaceId } = useParams<{ spaceId: string }>();
  const navigate = useNavigate();
  const [flash, setFlash] = useState<FlashbarProps.MessageDefinition[]>([]);
  const showError = useCallback((msg: string) => {
    setFlash([{ type: "error", content: msg, dismissible: true, onDismiss: () => setFlash([]) }]);
  }, []);

  // Delete confirmation
  const [deleteVisible, setDeleteVisible] = useState(false);
  const [deleting, setDeleting] = useState(false);

  // Refresh
  const [refreshing, setRefreshing] = useState(false);
  // System-wide exclusion patterns, to warn before refreshing a space whose
  // own (immutable) patterns differ from them.
  const [systemPatterns, setSystemPatterns] = useState<string[] | null>(null);
  const [refreshConfirmVisible, setRefreshConfirmVisible] = useState(false);

  const {
    searchPattern,
    setSearchPattern,
    typeFilter,
    setTypeFilter,
    components,
    searchedPattern,
    compLoading,
    semanticQuery,
    setSemanticQuery,
    semanticTopK,
    setSemanticTopK,
    semanticTopKTouched,
    semanticResults,
    searchedSemanticQuery,
    semanticLoading,
    syntacticDetail,
    syntacticFlow,
    syntacticDeps,
    syntacticDetailLoading,
    syntacticFlowLoading,
    syntacticDepsLoading,
    semanticDetail,
    semanticFlow,
    semanticDeps,
    semanticDetailLoading,
    semanticFlowLoading,
    semanticDepsLoading,
    syntacticDetailRef,
    semanticDetailRef,
    handleComponentSearch,
    handleSemanticSearch,
    handleSelectSyntactic,
    handleSelectSemantic,
    handleTraceSyntacticFlow,
    handleTraceSemanticFlow,
    handleShowSyntacticDeps,
    handleShowSemanticDeps,
  } = useComponentExplorer(spaceId, showError);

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
        e instanceof ApiError && e.isAuthz ? e.displayMessage : t("spaceDetail.errDeleteFailed", { message: e.message });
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
      const msg = e.message?.includes("is busy")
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
      />
    );
  }

  // ── Not found ────────────────────────────────────────────────────────
  if (currentStatus === "NOT_FOUND" && !space) {
    return <NotFoundView spaceId={spaceId} navigate={navigate} />;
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
              : <StatusIndicator type="success">{t("common.statusReady")}</StatusIndicator>}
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
          {status?.git_url != null && (
            <Button
              loading={refreshing || isRefreshing}
              disabled={refreshing || isRefreshing}
              onClick={requestRefresh}
            >
              {t("spaceDetail.refreshSpace")}
            </Button>
          )}
          <Button onClick={() => setDeleteVisible(true)} disabled={isRefreshing}>{t("spaceDetail.delete")}</Button>
        </SpaceBetween>}>
        {space!.space_name || status?.space_name || space!.space_id}
      </Header>

      {isRefreshing && <RefreshBanner status={status} space={space!} liveRefreshRun={liveRefreshRun} />}
      {isRefreshFailed && <RefreshFailedBanner status={status} liveRefreshRun={liveRefreshRun} />}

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
          content: <OverviewDocsTab overview={overview} status={status} overviewEnabled={overviewEnabled} isRefreshing={isRefreshing} />,
        },
        {
          label: t("spaceDetail.tabSyntactic"),
          id: "components",
          content: (
            <SpaceBetween size="l">
              <Table loading={compLoading} loadingText={t("spaceDetail.searching")} items={components} trackBy="id"
                empty={<Box textAlign="center" padding="l" color="inherit">
                  {searchedPattern === null ? t("spaceDetail.emptyComponents")
                    : searchedPattern ? t("spaceDetail.emptyComponentsNoMatch", { pattern: searchedPattern }) : t("spaceDetail.emptyComponentsNone")}
                </Box>}
                header={<Header counter={`(${components.length})`}>{t("spaceDetail.syntacticResults")}</Header>}
                filter={
                  <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
                    <div style={{ flex: 1 }}>
                      <Input value={searchPattern} onChange={({ detail }) => setSearchPattern(detail.value)}
                        placeholder={t("spaceDetail.patternPlaceholder")} type="search"
                        onKeyDown={({ detail }) => { if (detail.key === "Enter") handleComponentSearch(); }} />
                    </div>
                    <div style={{ minWidth: "160px" }}>
                      <Select selectedOption={typeOptions.find((o) => o.value === typeFilter.value) ?? typeOptions[0]} onChange={({ detail }) => setTypeFilter(detail.selectedOption as any)} options={typeOptions} />
                    </div>
                    <Button loading={compLoading} onClick={handleComponentSearch}>{t("spaceDetail.search")}</Button>
                  </div>
                }
                columnDefinitions={[
                  { id: "name", header: t("spaceDetail.colName"), cell: (item) => <Button variant="inline-link" onClick={() => handleSelectSyntactic(item.name)}>{item.display_name ?? item.name}</Button>, sortingField: "name" },
                  { id: "type", header: t("spaceDetail.colType"), cell: (item) => item.type },
                  { id: "language", header: t("spaceDetail.colLanguage"), cell: (item) => item.language },
                  ...(showBusinessRelevance ? [{ id: "relevance", header: t("spaceDetail.businessRelevance"), cell: (item: Record<string, any>) => <BusinessRelevanceSummary behavior={item.business_behavior} /> }] : []),
                  { id: "file", header: t("spaceDetail.colFile"), cell: (item) => <Box variant="code" fontSize="body-s">{item.file_path}</Box> },
                  { id: "lines", header: t("spaceDetail.colLines"), cell: (item) => `${item.line_number}–${item.end_line_number}` },
                ]} />
              {syntacticDetail && (
                <div ref={syntacticDetailRef}>
                <ComponentDetail component={syntacticDetail} flowData={syntacticFlow} depsData={syntacticDeps}
                  loading={syntacticDetailLoading} flowLoading={syntacticFlowLoading} depsLoading={syntacticDepsLoading}
                  onTraceFlow={handleTraceSyntacticFlow} onShowDeps={handleShowSyntacticDeps}
                  showBusinessRelevance={showBusinessRelevance} />
                </div>
              )}
            </SpaceBetween>
          ),
        },
        {
          label: t("spaceDetail.tabSemantic"),
          id: "semantic",
          content: (
            <SpaceBetween size="l">
            <Table loading={semanticLoading} loadingText={t("spaceDetail.searchingVectors")} items={semanticResults} trackBy="key" wrapLines
              empty={<Box textAlign="center" padding="l" color="inherit">
                {searchedSemanticQuery === null ? t("spaceDetail.emptyVectors")
                  : t("spaceDetail.emptyVectorsNoResults", { query: searchedSemanticQuery })}
              </Box>}
              header={<Header counter={`(${semanticResults.length})`}>{t("spaceDetail.semanticResults")}</Header>}
              filter={
                <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
                  <div style={{ flex: 1 }}>
                    <Input value={semanticQuery} onChange={({ detail }) => setSemanticQuery(detail.value)}
                      placeholder={t("spaceDetail.queryPlaceholder")} type="search"
                      onKeyDown={({ detail }) => { if (detail.key === "Enter") handleSemanticSearch(); }} />
                  </div>
                  <div style={{ minWidth: "80px", display: "flex", alignItems: "center", gap: "4px" }}>
                    <Box variant="awsui-key-label" fontSize="body-s">{t("spaceDetail.topK")}</Box>
                    <Input value={semanticTopK} onChange={({ detail }) => { semanticTopKTouched.current = true; setSemanticTopK(detail.value); }}
                      type="number" inputMode="numeric" ariaLabel={t("spaceDetail.topK")} />
                  </div>
                  <Button loading={semanticLoading} onClick={handleSemanticSearch}>{t("spaceDetail.searchVectors")}</Button>
                </div>
              }
              columnDefinitions={[
                { id: "key", header: t("spaceDetail.colComponent"), cell: (item) => {
                  const name = item.key ?? "";
                  return <Button variant="inline-link" onClick={() => handleSelectSemantic(name)}>{item.display_name ?? name}</Button>;
                }},
                { id: "type", header: t("spaceDetail.colType"), cell: (item) => item.metadata?.type ?? "—" },
                { id: "space", header: t("spaceDetail.colSpace"), cell: (item) => item.metadata?.space_id ?? "—" },
                ...(showBusinessRelevance ? [{ id: "relevance", header: t("spaceDetail.businessRelevance"), cell: (item: Record<string, any>) => <BusinessRelevanceSummary behavior={item.metadata} /> }] : []),
                { id: "description", header: t("spaceDetail.colDescription"), cell: (item) => { const d = item.metadata?.description ?? ""; return <Box variant="p" fontSize="body-s">{d}</Box>; } },
              ]} />
              {semanticDetail && (
                <div ref={semanticDetailRef}>
                <ComponentDetail component={semanticDetail} flowData={semanticFlow} depsData={semanticDeps}
                  loading={semanticDetailLoading} flowLoading={semanticFlowLoading} depsLoading={semanticDepsLoading}
                  onTraceFlow={handleTraceSemanticFlow} onShowDeps={handleShowSemanticDeps}
                  showBusinessRelevance={showBusinessRelevance} />
                </div>
              )}
            </SpaceBetween>
          ),
        },
      ]} />
      {deleteModal}
      {refreshConfirmModal}
    </SpaceBetween>
  );
}
