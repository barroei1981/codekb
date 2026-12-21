import { useState } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Table from "@cloudscape-design/components/table";
import BreadcrumbGroup from "@cloudscape-design/components/breadcrumb-group";
import Flashbar, { FlashbarProps } from "@cloudscape-design/components/flashbar";
import Modal from "@cloudscape-design/components/modal";
import Spinner from "@cloudscape-design/components/spinner";
import Badge from "@cloudscape-design/components/badge";
import Alert from "@cloudscape-design/components/alert";
import TextFilter from "@cloudscape-design/components/text-filter";
import Pagination from "@cloudscape-design/components/pagination";
import KeyValuePairs from "@cloudscape-design/components/key-value-pairs";
import Link from "@cloudscape-design/components/link";
import Tabs from "@cloudscape-design/components/tabs";
import { api } from "../api/client";
import OverviewPanel from "./hyperspace-detail/OverviewPanel";
import { MIN_SPACES, useMemberEditing } from "./hyperspace-detail/useMemberEditing";
import { useHyperspaceOverview } from "./hyperspace-detail/useHyperspaceOverview";
import { statusIndicator } from "./hyperspace-detail/status";

export default function HyperspaceDetail() {
  const { t } = useTranslation();
  const { hyperspaceId } = useParams<{ hyperspaceId: string }>();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const {
    data: hyperspace,
    isLoading: hsLoading,
    isError: hsError,
    error: hsErrorObj,
  } = useQuery({
    queryKey: ["hyperspace", hyperspaceId],
    queryFn: () => api.getHyperspace(hyperspaceId!),
    enabled: !!hyperspaceId,
  });

  const { data: spaces = [] } = useQuery({
    queryKey: ["spaces"],
    queryFn: () => api.listSpaces(),
  });

  const [flash, setFlash] = useState<FlashbarProps.MessageDefinition[]>([]);
  const [deleteVisible, setDeleteVisible] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const [activeTabId, setActiveTabId] = useState("overview");

  const showError = (msg: string) =>
    setFlash([{ type: "error", content: msg, dismissible: true, onDismiss: () => setFlash([]) }]);

  const {
    memberIds,
    memberRows,
    availableSpaces,
    memberSelection,
    setMemberSelection,
    memberFilter,
    setMemberFilter,
    memberPage,
    setMemberPage,
    addSelection,
    setAddSelection,
    addFilter,
    setAddFilter,
    addPage,
    setAddPage,
    pageSize,
    filteredMembers,
    filteredAvailable,
    memberPageItems,
    addPageItems,
    removeMembers,
    addSpaces,
    dirty,
    canSave,
    saving,
    handleSave,
    handleReset,
  } = useMemberEditing(hyperspaceId, hyperspace, spaces, setFlash, showError);

  const overview = useHyperspaceOverview(hyperspaceId, hyperspace, showError);
  const {
    overviewDocDefs,
    overviewSubmitting,
    overviewConfirmVisible,
    setOverviewConfirmVisible,
    isStale,
    generateOverview,
  } = overview;

  const handleDelete = async () => {
    if (!hyperspaceId) return;
    setDeleting(true);
    try {
      await api.deleteHyperspace(hyperspaceId);
      queryClient.invalidateQueries({ queryKey: ["hyperspaces"] });
      navigate("/hyperspaces");
    } catch (e: any) {
      showError(t("hyperspaceDetail.deleteFailed", { message: e.message }));
      setDeleting(false);
    }
  };

  const breadcrumbs = (
    <BreadcrumbGroup
      items={[
        { text: t("common.breadcrumbRoot"), href: "/" },
        { text: t("nav.hyperspaces"), href: "/hyperspaces" },
        { text: hyperspace?.name ?? hyperspaceId ?? "", href: `/hyperspaces/${hyperspaceId}` },
      ]}
      onFollow={(e) => {
        e.preventDefault();
        navigate(e.detail.href);
      }}
    />
  );

  if (hsLoading) {
    return (
      <SpaceBetween size="l">
        {breadcrumbs}
        <Box textAlign="center" padding="xxl">
          <Spinner size="large" />
        </Box>
      </SpaceBetween>
    );
  }

  if (hsError || !hyperspace) {
    return (
      <SpaceBetween size="l">
        {breadcrumbs}
        <Box textAlign="center" padding="xxl">
          <b>{t("hyperspaceDetail.notFoundTitle")}</b>
          <Box variant="p" color="text-body-secondary" padding={{ top: "xs" }}>
            {(hsErrorObj as Error)?.message || t("hyperspaceDetail.notFoundDefault")}
          </Box>
          <Box padding={{ top: "s" }}>
            <Button onClick={() => navigate("/hyperspaces")}>{t("hyperspaceDetail.backToHyperspaces")}</Button>
          </Box>
        </Box>
      </SpaceBetween>
    );
  }

  const missing = new Set(hyperspace.missing_space_ids ?? []);
  const inaccessibleIds = hyperspace.inaccessible_space_ids ?? [];
  const inaccessible = new Set(inaccessibleIds);

  return (
    <SpaceBetween size="l">
      {breadcrumbs}
      <Flashbar items={flash} />

      <Header
        variant="h1"
        actions={
          <SpaceBetween direction="horizontal" size="xs">
            <Button onClick={() => navigate("/hyperspaces")}>{t("hyperspaceDetail.backToHyperspaces")}</Button>
            <Button onClick={() => setDeleteVisible(true)}>{t("hyperspaceDetail.delete")}</Button>
          </SpaceBetween>
        }
      >
        {hyperspace.name}
      </Header>

      {hyperspace.invalid && (
        <Alert type="warning" header={t("hyperspaceDetail.invalidHeader")}>
          {t("hyperspaceDetail.invalidBodyPrefix")}<b>{t("common.statusDeleted")}</b>{t("hyperspaceDetail.invalidBodySuffix", { min: MIN_SPACES })}
        </Alert>
      )}

      {inaccessibleIds.length > 0 && (
        <Alert type="warning" header={t("hyperspaceDetail.noAccessHeader")}>
          {t("hyperspaceDetail.noAccessBody", { count: inaccessibleIds.length, ids: inaccessibleIds.join(", ") })}
        </Alert>
      )}

      <Container header={<Header variant="h2">{t("hyperspaceDetail.detailsHeader")}</Header>}>
        <SpaceBetween size="l">
          <KeyValuePairs
            columns={3}
            items={[
              { label: t("hyperspaceDetail.detailName"), value: hyperspace.name },
              { label: t("hyperspaceDetail.detailId"), value: <Box variant="code">{hyperspace.hyperspace_id}</Box> },
              { label: t("hyperspaceDetail.detailCreatedBy"), value: hyperspace.created_by || "—" },
              {
                label: t("hyperspaceDetail.detailUpdated"),
                value: hyperspace.updated_at
                  ? new Date(hyperspace.updated_at).toLocaleString(undefined, {
                      year: "numeric",
                      month: "short",
                      day: "2-digit",
                      hour: "2-digit",
                      minute: "2-digit",
                    })
                  : "—",
              },
            ]}
          />
        </SpaceBetween>
      </Container>

      <Tabs
        activeTabId={activeTabId}
        onChange={({ detail }) => setActiveTabId(detail.activeTabId)}
        tabs={[
          {
            label: t("hyperspaceDetail.tabOverview"),
            id: "overview",
            content: (
              <OverviewPanel hyperspace={hyperspace} overview={overview} />
            ),
          },
          {
            label: t("hyperspaceDetail.tabMembers"),
            id: "members",
            content: (
              <SpaceBetween size="l">
      {/* Current members */}
      <Table
        selectionType="multi"
        selectedItems={memberSelection}
        onSelectionChange={({ detail }) => setMemberSelection(detail.selectedItems)}
        items={memberPageItems}
        trackBy="space_id"
        variant="container"
        empty={
          <Box textAlign="center" padding="m" color="inherit">
            {t("hyperspaceDetail.membersEmpty")}
          </Box>
        }
        header={
          <Header
            counter={`(${memberRows.length})`}
            description={t("hyperspaceDetail.membersDescription")}
            actions={
              <Button
                disabled={memberSelection.length === 0}
                onClick={() => removeMembers(memberSelection.map((m) => m.space_id))}
              >
                {t("hyperspaceDetail.removeSelected")}
              </Button>
            }
          >
            {t("hyperspaceDetail.membersHeader")}
          </Header>
        }
        filter={
          <TextFilter
            filteringText={memberFilter}
            filteringPlaceholder={t("hyperspaceDetail.findMembersPlaceholder")}
            onChange={({ detail }) => {
              setMemberFilter(detail.filteringText);
              setMemberPage(1);
            }}
          />
        }
        pagination={
          <Pagination
            currentPageIndex={memberPage}
            pagesCount={Math.max(1, Math.ceil(filteredMembers.length / pageSize))}
            ariaLabels={{ nextPageLabel: t("hyperspaceDetail.pageNext"), previousPageLabel: t("hyperspaceDetail.pagePrevious"), pageLabel: (n) => t("hyperspaceDetail.pageLabel", { page: n }) }}
            onChange={({ detail }) => setMemberPage(detail.currentPageIndex)}
          />
        }
        columnDefinitions={[
          {
            id: "name",
            header: t("hyperspaceDetail.colName"),
            cell: (m) => {
              // Not a link when the space is gone or the caller can't read it —
              // following it would only land on a not-found / access-denied page.
              const unclickable =
                m.status === "MISSING" ||
                m.status === "NOT_FOUND" ||
                inaccessible.has(m.space_id);
              return (
                <div>
                  {unclickable ? (
                    <Box fontWeight="bold">{m.space_name || m.space_id}</Box>
                  ) : (
                    <Link
                      fontSize="body-m"
                      onFollow={(e) => { e.preventDefault(); navigate(`/spaces/${m.space_id}`); }}
                      href={`/spaces/${m.space_id}`}
                    >
                      <b>{m.space_name || m.space_id}</b>
                    </Link>
                  )}
                  <div style={{ fontSize: 11, color: "#687078", marginTop: 2 }}>{m.space_id}</div>
                </div>
              );
            },
          },
          { id: "status", header: t("hyperspaceDetail.colStatus"), cell: (m) => statusIndicator(m.status, t) },
          {
            id: "access",
            header: t("hyperspaceDetail.colAccess"),
            cell: (m) =>
              m.status === "MISSING" || m.status === "NOT_FOUND" ? (
                "—"
              ) : inaccessible.has(m.space_id) ? (
                <StatusIndicator type="warning">{t("hyperspaceDetail.accessNo")}</StatusIndicator>
              ) : (
                <StatusIndicator type="success">{t("hyperspaceDetail.accessYes")}</StatusIndicator>
              ),
          },
          { id: "components", header: t("hyperspaceDetail.colComponents"), cell: (m) => m.component_count ?? "—" },
          {
            id: "languages",
            header: t("hyperspaceDetail.colLanguages"),
            cell: (m) =>
              m.languages && m.languages.length > 0 ? (
                <SpaceBetween direction="horizontal" size="xxs">
                  {m.languages.map((l) => (
                    <Badge key={l} color="blue">
                      {l}
                    </Badge>
                  ))}
                </SpaceBetween>
              ) : (
                "—"
              ),
          },
          {
            id: "actions",
            header: "",
            cell: (m) => (
              <Button variant="inline-link" onClick={() => removeMembers([m.space_id])}>
                {t("hyperspaceDetail.remove")}
              </Button>
            ),
          },
        ]}
      />

      {/* Add spaces */}
      <Table
        selectionType="multi"
        selectedItems={addSelection}
        onSelectionChange={({ detail }) => setAddSelection(detail.selectedItems)}
        items={addPageItems}
        trackBy="space_id"
        variant="container"
        empty={
          <Box textAlign="center" padding="m" color="inherit">
            {t("hyperspaceDetail.availableEmpty")}
          </Box>
        }
        header={
          <Header
            counter={`(${availableSpaces.length})`}
            description={t("hyperspaceDetail.availableDescription")}
            actions={
              <Button
                disabled={addSelection.length === 0}
                onClick={() => addSpaces(addSelection)}
              >
                {t("hyperspaceDetail.addSelected")}
              </Button>
            }
          >
            {t("hyperspaceDetail.addSpaces")}
          </Header>
        }
        filter={
          <TextFilter
            filteringText={addFilter}
            filteringPlaceholder={t("hyperspaceDetail.findToAddPlaceholder")}
            onChange={({ detail }) => {
              setAddFilter(detail.filteringText);
              setAddPage(1);
            }}
          />
        }
        pagination={
          <Pagination
            currentPageIndex={addPage}
            pagesCount={Math.max(1, Math.ceil(filteredAvailable.length / pageSize))}
            ariaLabels={{ nextPageLabel: t("hyperspaceDetail.pageNext"), previousPageLabel: t("hyperspaceDetail.pagePrevious"), pageLabel: (n) => t("hyperspaceDetail.pageLabel", { page: n }) }}
            onChange={({ detail }) => setAddPage(detail.currentPageIndex)}
          />
        }
        columnDefinitions={[
          {
            id: "name",
            header: t("hyperspaceDetail.colName"),
            cell: (s) => (
              <div>
                <Box fontWeight="bold">{s.space_name || s.space_id}</Box>
                <div style={{ fontSize: 11, color: "#687078", marginTop: 2 }}>{s.space_id}</div>
              </div>
            ),
          },
          { id: "components", header: t("hyperspaceDetail.colComponents"), cell: (s) => s.component_count ?? "—" },
          {
            id: "languages",
            header: t("hyperspaceDetail.colLanguages"),
            cell: (s) =>
              s.languages && s.languages.length > 0 ? (
                <SpaceBetween direction="horizontal" size="xxs">
                  {s.languages.map((l) => (
                    <Badge key={l} color="blue">
                      {l}
                    </Badge>
                  ))}
                </SpaceBetween>
              ) : (
                "—"
              ),
          },
          {
            id: "actions",
            header: "",
            cell: (s) => (
              <Button variant="inline-link" onClick={() => addSpaces([s])}>
                {t("hyperspaceDetail.add")}
              </Button>
            ),
          },
        ]}
      />

      {/* Sticky-ish save bar */}
      <Box>
        <SpaceBetween direction="horizontal" size="xs">
          <Button variant="primary" loading={saving} disabled={!canSave} onClick={handleSave}>
            {t("hyperspaceDetail.saveChanges")}
          </Button>
          <Button disabled={!dirty || saving} onClick={handleReset}>
            {t("hyperspaceDetail.discardChanges")}
          </Button>
          {dirty && memberIds.length < MIN_SPACES && (
            <Box color="text-status-error" padding={{ top: "xxs" }}>
              {t("hyperspaceDetail.minSpaces", { min: MIN_SPACES })}
            </Box>
          )}
        </SpaceBetween>
      </Box>
              </SpaceBetween>
            ),
          },
        ]}
      />

      <Modal
        visible={deleteVisible}
        onDismiss={() => setDeleteVisible(false)}
        header={t("hyperspaceDetail.deleteHeader")}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button onClick={() => setDeleteVisible(false)}>{t("common.cancel")}</Button>
              <Button variant="primary" loading={deleting} onClick={handleDelete}>
                {t("hyperspaceDetail.delete")}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        {t("hyperspaceDetail.deleteBodyPrefix")}<Box variant="code">{hyperspace.name}</Box>{t("hyperspaceDetail.deleteBodySuffix")}
      </Modal>

      {/* Hyperspace overview generation confirmation (cost/time warning) */}
      <Modal
        visible={overviewConfirmVisible}
        onDismiss={() => setOverviewConfirmVisible(false)}
        header={t("hyperspaceDetail.confirmHeader")}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button onClick={() => setOverviewConfirmVisible(false)}>{t("common.cancel")}</Button>
              <Button
                variant="primary"
                iconName="gen-ai"
                loading={overviewSubmitting}
                onClick={generateOverview}
              >
                {t("hyperspaceDetail.generate")}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        {overviewDocDefs.length > 0 && !isStale ? (
          <SpaceBetween size="m">
            <Box variant="p">
              {t("hyperspaceDetail.confirmUpToDate")}
            </Box>
          </SpaceBetween>
        ) : (
          <SpaceBetween size="m">
            <Box variant="p">
              {t("hyperspaceDetail.confirmBodyPrefix")}<b>{hyperspace.space_ids.length}</b>{t("hyperspaceDetail.confirmBodySuffix", { count: hyperspace.space_ids.length })}
            </Box>
            <Alert type="warning">
              {t("hyperspaceDetail.confirmWarning")}
            </Alert>
          </SpaceBetween>
        )}
      </Modal>
    </SpaceBetween>
  );
}
